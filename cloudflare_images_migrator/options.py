"""CLI and a small, explicit set of non-secret YAML settings."""

import argparse
import os
import re
import sys
from pathlib import Path

import yaml

from .delivery import VARIANT, MigrationError
from .images import QUALITY
from .plan import HOST
from .references import EXTENSIONS

LIMITS = {
    "workers": (1, 16, "Concurrent requests"),
    "rate": (1, 20, "Requests per second"),
    "retries": (0, 5, "Safe retries"),
    "timeout": (1, 300, "Network timeout in seconds"),
}

DEFAULTS = {
    "workers": 4,
    "rate": 3,
    "retries": 3,
    "timeout": 30,
    "backup": True,
    "private": False,
    "variant": "public",
    "private_prefix": None,
    "file_types": sorted(EXTENSIONS),
    "exclude_dirs": [],
    "web_root": ".",
    "allow_host": [],
    "allow_svg": False,
    "strict": False,
    "optimization_level": "original",
}


def _load(path: Path) -> dict:
    if not path.is_file() or path.stat().st_size > 65536:
        raise MigrationError("Use a YAML settings file of at most 64 KiB.")
    try:
        settings = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (yaml.YAMLError, ValueError, RecursionError) as exc:
        raise MigrationError("Invalid settings YAML.") from exc
    if not isinstance(settings, dict) or not settings.keys() <= DEFAULTS.keys():
        raise MigrationError(
            "Unknown settings. See config.yaml.example and keep credentials in the environment."
        )
    return settings


def _sequence(values, name):
    if isinstance(values, str):
        values = values.split(",")
    if not isinstance(values, list) or not all(isinstance(v, str) and v.strip() for v in values):
        raise MigrationError(f"Expected a list of names for {name}.")
    return {v.strip().casefold() for v in values}


def parse(argv=None):
    parser = argparse.ArgumentParser(
        prog="cf-images-migrate",
        description="Preview image migrations locally. Add --apply to upload and rewrite.",
        allow_abbrev=False,
    )
    parser.add_argument("source", nargs="?", type=Path, help="Project directory or ZIP archive.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="Upload images and write results.")
    mode.add_argument("--dry-run", action="store_true", help="Preview offline (default).")
    parser.add_argument("--config-file", type=Path, help="Explicit YAML settings file.")
    parser.add_argument("--account-id", help="Defaults to CLOUDFLARE_ACCOUNT_ID.")
    parser.add_argument(
        "--verbose", "-v", action="store_true", help="List affected documents and upload sources."
    )
    parser.add_argument(
        "--strict", action="store_true", default=None, help="Fail on reported skips."
    )
    parser.add_argument(
        "--output-dir", type=Path, help="Work on a new copy outside the source tree."
    )
    parser.add_argument(
        "--backup",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Retain originals of changed documents (default for in-place edits).",
    )
    parser.add_argument("--manifest", type=Path, help="Write a new JSON image map.")
    parser.add_argument(
        "--manifest-only",
        action="store_true",
        help="Upload without rewriting. Requires --manifest.",
    )
    parser.add_argument("--export-csv", type=Path, help="Write a new per-run CSV report.")
    parser.add_argument("--show-stats", action="store_true", help="Show local cache counts.")
    cache = parser.add_mutually_exclusive_group()
    cache.add_argument("--cache", type=Path, help="SQLite cache outside the source directory.")
    cache.add_argument("--no-cache", action="store_true", help="Disable persistent caching.")

    inputs = parser.add_argument_group("discovery")
    inputs.add_argument("--web-root", help="Subdirectory for leading-slash image paths.")
    inputs.add_argument("--file-types", help="Comma-separated extensions, such as html,css,md.")
    inputs.add_argument("--exclude-dirs", help="Additional directory names, comma-separated.")
    inputs.add_argument(
        "--allow-host",
        action="append",
        help="Allow Cloudflare to fetch this exact HTTPS host. Repeatable.",
    )
    inputs.add_argument(
        "--allow-svg", action="store_true", default=None, help="Accept simple local SVG artwork."
    )
    inputs.add_argument(
        "--optimization-level",
        choices=["original", *QUALITY],
        help="Re-encode static images when smaller. Originals stay on disk.",
    )

    delivery = parser.add_argument_group("delivery")
    delivery.add_argument("--variant", help="Existing Cloudflare variant (default public).")
    delivery.add_argument(
        "--private",
        "--require-signed-urls",
        action="store_true",
        default=None,
        help="Require signed delivery. Use --private-prefix or --manifest-only.",
    )
    delivery.add_argument(
        "--private-prefix",
        help="Rewrite to your authenticated route, e.g. /media. Implies --private.",
    )
    delivery.add_argument(
        "--sign-url", help="Sign one unsigned delivery URL with CLOUDFLARE_IMAGES_SIGNING_KEY."
    )
    delivery.add_argument("--ttl", type=int, help="Signed link lifetime in seconds (default 300).")

    for option, (low, high, label) in LIMITS.items():
        parser.add_argument(
            f"--{option}", type=int, help=f"{label}, {low} to {high} (default {DEFAULTS[option]})."
        )
    argv = sys.argv[1:] if argv is None else argv
    if any(arg.split("=", 1)[0] in {"--api-token", "--signing-key"} for arg in argv):
        parser.error("Supply API tokens and signing keys through environment variables.")
    args = parser.parse_args(argv)
    if args.sign_url is not None:
        if args.source or args.apply or args.show_stats:
            parser.error("Use --sign-url separately from migration and statistics.")
        return args
    if args.ttl is not None:
        parser.error("--ttl requires --sign-url.")
    if not args.source and (not args.show_stats or args.apply):
        parser.error("Provide a source directory or ZIP file.")
    settings = DEFAULTS | (_load(args.config_file) if args.config_file else {})
    for key, default in settings.items():
        value = getattr(args, key)
        setattr(args, key, default if value is None else value)

    for key in ("backup", "private", "strict", "allow_svg"):
        if type(getattr(args, key)) is not bool:
            parser.error(f"{key} must be true or false.")
    for key, (low, high, _) in LIMITS.items():
        value = getattr(args, key)
        if type(value) is not int or not low <= value <= high:
            parser.error(f"{key} must be an integer from {low} to {high}.")
    if not isinstance(args.variant, str) or not VARIANT.fullmatch(args.variant):
        parser.error("Use a simple named variant.")
    if args.optimization_level not in ["original", *QUALITY]:
        parser.error("Unknown optimization level.")
    args.allow_host = _sequence(args.allow_host, "allow_host")
    if any(not HOST.fullmatch(host) for host in args.allow_host):
        parser.error("--allow-host requires an exact DNS name without scheme, port or wildcard.")
    args.file_types = {"." + v.lstrip(".") for v in _sequence(args.file_types, "file_types")}
    if not args.file_types or not args.file_types <= EXTENSIONS:
        parser.error("Use only supported file extensions.")
    args.exclude_dirs = _sequence(args.exclude_dirs, "exclude_dirs")
    if not isinstance(args.web_root, str):
        parser.error("Invalid web root.")
    args.web_root = Path(args.web_root)
    if args.web_root.anchor or any(
        part.startswith(".") or ":" in part or "\\" in part for part in args.web_root.parts
    ):
        parser.error("Use a project-relative web root without hidden directories or '..'.")
    if args.private_prefix is not None:
        if not isinstance(args.private_prefix, str) or not re.fullmatch(
            r"(?:/[A-Za-z0-9_-]+)+", args.private_prefix
        ):
            parser.error("Use a root-relative private prefix such as /media.")
        args.private = True
    if args.manifest_only and (not args.manifest or args.output_dir):
        parser.error("--manifest-only requires --manifest and cannot be used with --output-dir.")
    if args.apply and args.private and not (args.private_prefix or args.manifest_only):
        parser.error(
            "--private requires --private-prefix or --manifest-only to avoid broken links."
        )
    args.account_id = (
        args.account_id or os.getenv("CLOUDFLARE_ACCOUNT_ID") or os.getenv("CF_ACCOUNT_ID", "")
    ).lower()
    if args.cache is None and not args.no_cache and (args.apply or args.show_stats):
        try:
            base = Path(os.getenv("XDG_CACHE_HOME") or Path.home() / ".cache")
        except RuntimeError as exc:
            raise MigrationError("No home directory. Set --cache PATH or use --no-cache.") from exc
        args.cache = base / "cloudflare-images-migrator" / "v2.sqlite3"
    return args
