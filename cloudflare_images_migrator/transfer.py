"""Schedule unique uploads and keep all SQLite access on the calling thread."""

import sqlite3
from collections.abc import Iterator
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from .api import ImagesAPI
from .delivery import MigrationError
from .filesystem import linked
from .plan import Asset, Plan


@dataclass
class Results:
    urls: dict[str, str] = field(default_factory=dict)
    reused: int = 0

    def replacements(self, prefix: str | None) -> dict[str, str]:
        if not prefix:
            return self.urls
        return {key: prefix + "/" + url.split("/", 4)[-1] for key, url in self.urls.items()}


@contextmanager
def cache(path: Path | None) -> Iterator[sqlite3.Connection]:
    if path is not None:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if linked(path) or (path.exists() and (not path.is_file() or path.stat().st_nlink != 1)):
            raise MigrationError("Refusing a linked or non-regular cache file.")
        if not path.exists():
            path.touch(mode=0o600, exist_ok=False)
    db = sqlite3.connect(path or ":memory:", isolation_level=None)
    try:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("""
            CREATE TABLE IF NOT EXISTS uploads (
                account TEXT NOT NULL,
                private INTEGER NOT NULL,
                digest TEXT NOT NULL,
                image_id TEXT NOT NULL,
                PRIMARY KEY(account, private, digest)
            ) WITHOUT ROWID
        """)
        yield db
    finally:
        db.close()


def _transfer(
    api: ImagesAPI, root: Path, asset: Asset, variant: str, private: bool, cached: str | None
) -> tuple[str, bool]:
    if cached:
        url = api.lookup(cached, variant, private)
        if url:
            return url, True
    return asset.upload(root, api, variant, private), False


def transfer(plan: Plan, root: Path, api: ImagesAPI, db: sqlite3.Connection, options) -> Results:
    """Keep at most one outstanding job per worker. Drain successes even on failure."""
    results = Results()
    if not plan.assets:
        return results
    api.check_variants(options.variant, options.private)
    source = iter(plan.assets.values())
    pending = {}
    failure = None
    with ThreadPoolExecutor(max_workers=options.workers) as pool:
        while True:
            while failure is None and len(pending) < options.workers:
                asset = next(source, None)
                if asset is None:
                    break
                identity = (options.account_id, options.private, asset.key)
                row = (
                    db.execute(
                        "SELECT image_id FROM uploads WHERE account=? AND private=? AND digest=?",
                        identity,
                    ).fetchone()
                    if isinstance(asset.source, Path)
                    else None
                )
                future = pool.submit(
                    _transfer,
                    api,
                    root,
                    asset,
                    options.variant,
                    options.private,
                    row[0] if row else None,
                )
                pending[future] = asset
            if not pending:
                break
            done, _ = wait(pending, return_when=FIRST_COMPLETED)
            for future in done:
                asset = pending.pop(future)
                try:
                    url, reused = future.result()
                except (MigrationError, OSError) as exc:
                    failure = failure or exc
                    continue
                if not reused and isinstance(asset.source, Path):
                    db.execute(
                        "INSERT OR REPLACE INTO uploads VALUES (?, ?, ?, ?)",
                        (options.account_id, options.private, asset.key, url.split("/")[-2]),
                    )
                results.urls[asset.key] = url
                results.reused += int(reused)
    if failure:
        raise failure
    return results
