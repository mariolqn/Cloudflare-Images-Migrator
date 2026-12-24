"""User-facing orchestration. No uploads or persistent output in preview mode."""

import csv
import json
import os
import sqlite3
import sys
import tempfile
import zipfile
from collections import Counter
from contextlib import ExitStack, closing, contextmanager
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from .api import ImagesAPI
from .delivery import MigrationError, sign_url
from .filesystem import rewrite, workspace
from .options import parse
from .plan import Plan, Planner
from .transfer import Results, cache, transfer


def _stats(path: Path | None) -> None:
    if path is None or not path.exists():
        print("No persistent cache.")
        return
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        rows = dict(db.execute("SELECT private, count(*) FROM uploads GROUP BY private"))
    print(
        f"Cached local images across accounts: {rows.get(0, 0)} public, {rows.get(1, 0)} private."
    )


@contextmanager
def _report(path: Path, root: Path):
    if path.resolve().is_relative_to(root):
        raise MigrationError("Save reports outside the project tree.")
    with open(
        path, "x", encoding="utf-8", newline="", opener=lambda p, flags: os.open(p, flags, 0o600)
    ) as handle:
        try:
            yield handle
        except BaseException:
            handle.close()
            path.unlink(missing_ok=True)
            raise


def _reports(plan: Plan, results: Results, private: bool, manifest, report) -> None:
    if manifest is None and report is None:
        return
    counts = Counter(key for doc in plan.documents for _, _, key in doc.edits)
    images = {}
    for key in plan.assets:
        url = results.urls[key]
        image_id = url.split("/")[-2]
        images[image_id] = {
            "url": url,
            "sources": plan.sources[key],
            "references": counts[key],
        }
    if manifest is not None:
        json.dump({"private": private, "images": images}, manifest, indent=2)
        manifest.write("\n")
        manifest.flush()
    if report is not None:
        writer = csv.writer(report)
        writer.writerow(["image_id", "delivery_url", "private", "references"])
        for image_id, image in images.items():
            writer.writerow([image_id, image["url"], private, image["references"]])
        report.flush()


def migrate(args) -> None:
    output = args.output_dir
    if args.source.is_file() and not args.manifest_only and output is None:
        output = args.source.with_name(args.source.stem + "_migrated")

    with ExitStack() as stack:
        scratch = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="cf-images-")))
        root = stack.enter_context(workspace(args.source, output if args.apply else None, scratch))
        plan = Planner(root, scratch, args).build()
        label = "Private" if args.private else "Public"
        print(f"{label} delivery, variant {args.variant!r}. {plan.summary()}")
        for reason, count in sorted(plan.skipped.items()):
            print(f"Skipped {count}: {reason}.")
        if args.verbose or not args.apply:
            for document in plan.documents:
                print(f"  {str(document.path)!r}: {len(document.edits)}")
        if args.verbose:
            for key, asset in plan.assets.items():
                if isinstance(asset.source, str):
                    print(f"  Remote: {urlsplit(asset.source).hostname} ({key[4:16]})")
                else:
                    for path in plan.sources[key]:
                        print(f"  Local: {path!r} ({key[:12]})")
        if args.strict and plan.skipped:
            raise MigrationError("Resolve skipped inputs or run without --strict.")
        if not args.apply:
            print("Preview only. Use --apply to upload and write results.")
            return
        if args.cache and args.cache.resolve().is_relative_to(args.source.resolve()):
            raise MigrationError("Keep the cache outside the source tree or use --no-cache.")
        source = args.source.resolve()
        destinations = [
            path.resolve() for path in (args.manifest, args.export_csv, output, args.cache) if path
        ]
        if len(destinations) != len(set(destinations)) or (
            output
            and any(
                path != output.resolve() and path.is_relative_to(output.resolve())
                for path in destinations
            )
        ):
            raise MigrationError("Use separate paths for output, cache and reports.")
        manifest = stack.enter_context(_report(args.manifest, source)) if args.manifest else None
        report = stack.enter_context(_report(args.export_csv, source)) if args.export_csv else None
        results = Results()
        if plan.assets:
            token = os.getenv("CLOUDFLARE_API_TOKEN") or os.getenv("CF_API_TOKEN", "")
            api = ImagesAPI(
                args.account_id,
                token,
                workers=args.workers,
                rate=args.rate,
                retries=args.retries,
                timeout=args.timeout,
            )
            stack.callback(api.close)
            db = stack.enter_context(cache(args.cache))
            results = transfer(plan, root, api, db, args)
        _reports(plan, results, args.private, manifest, report)
        backup = None
        if not args.manifest_only:
            backup = rewrite(
                root,
                plan.documents,
                results.replacements(args.private_prefix),
                args.backup and output is None,
            )
    print(
        f"Uploaded {len(results.urls) - results.reused}, reused {results.reused}. "
        f"Rewrote {0 if args.manifest_only else len(plan.documents)} files."
    )
    if backup:
        print(f"Original documents: {str(backup)!r}")
    if output:
        print(f"Output: {str(output)!r}")


def main(argv=None) -> int:
    try:
        args = parse(argv)
        if args.sign_url is not None:
            try:
                print(
                    sign_url(
                        args.sign_url,
                        os.getenv("CLOUDFLARE_IMAGES_SIGNING_KEY", ""),
                        ttl=300 if args.ttl is None else args.ttl,
                    )
                )
            except ValueError as exc:
                raise MigrationError(str(exc)) from exc
            return 0
        if args.source:
            migrate(args)
        if args.show_stats:
            _stats(args.cache)
        return 0
    except KeyboardInterrupt:
        print(
            "Interrupted. Check Cloudflare for completed uploads before retrying.", file=sys.stderr
        )
        return 130
    except (MigrationError, OSError, zipfile.BadZipFile, sqlite3.Error) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except httpx.HTTPError as exc:
        print(f"Cloudflare request failed ({type(exc).__name__}).", file=sys.stderr)
        return 1
