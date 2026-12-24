"""Confined file access, bounded ZIP extraction and recoverable source edits."""

import hashlib
import os
import re
import shutil
import stat
import tempfile
import zipfile
from contextlib import contextmanager
from pathlib import Path

from .delivery import MigrationError

TEXT_LIMIT = 8_000_000
ZIP_ENTRIES = 20_000
ZIP_LIMIT = 512_000_000


def linked(path: Path) -> bool:
    return path.is_symlink() or getattr(path, "is_junction", lambda: False)()


def read_file(root: Path, relative: Path, limit: int) -> bytes:
    if relative.is_absolute() or ".." in relative.parts or relative.drive:
        raise MigrationError("Path escapes the project.")
    path = root
    for part in relative.parts:
        path /= part
        if linked(path):
            raise MigrationError(f"Refusing a linked path: {str(relative)!r}.")
    info = path.stat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > limit:
        raise MigrationError(
            f"Expected a regular, unlinked file of at most {limit} bytes: {str(relative)!r}."
        )
    with path.open("rb") as source:
        if not os.path.samestat(info, os.fstat(source.fileno())):
            raise MigrationError("File changed while opening.")
        data = source.read(limit + 1)
    if len(data) > limit:
        raise MigrationError("File grew beyond the size limit.")
    return data


def extract(archive: Path, root: Path) -> None:
    """Preflight the entire directory before writing any member."""
    if archive.stat().st_size > ZIP_LIMIT:
        raise MigrationError("ZIP exceeds 512 MB.")
    with zipfile.ZipFile(archive) as source:
        entries = source.infolist()
        if len(entries) > ZIP_ENTRIES or sum(item.file_size for item in entries) > ZIP_LIMIT:
            raise MigrationError("ZIP exceeds the entry count or expanded size limit.")
        names = set()
        for entry in entries:
            name = entry.filename.rstrip("/")
            parts = name.split("/")
            kind = stat.S_IFMT(entry.external_attr >> 16)
            if (
                entry.orig_filename != entry.filename
                or "\\" in name
                or ":" in name
                or any(
                    part in {"", ".", ".."}
                    or part.endswith((" ", "."))
                    or re.fullmatch(r"(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?", part, re.I)
                    for part in parts
                )
                or kind not in {0, stat.S_IFREG, stat.S_IFDIR}
                or entry.flag_bits & 1
                or name.casefold() in names
                or len(parts) > 64
                or entry.compress_type not in {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED}
            ):
                raise MigrationError("Unsafe, duplicate or unsupported ZIP entry.")
            names.add(name.casefold())
        for entry in entries:
            path = root / entry.filename
            if entry.is_dir():
                path.mkdir(parents=True, exist_ok=True)
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                with source.open(entry) as src, path.open("xb") as dst:
                    shutil.copyfileobj(src, dst, length=128 * 1024)


def _copy_tree(source: Path, target: Path) -> None:
    """Copy regular project files without following links, including in excluded trees."""

    def ignore(directory, names):
        skipped = []
        for name in names:
            path = Path(directory) / name
            if (
                name == ".git"
                or linked(path)
                or not (path.is_dir() or (path.is_file() and path.stat().st_nlink == 1))
            ):
                skipped.append(name)
        return skipped

    shutil.copytree(source, target, ignore=ignore)


@contextmanager
def workspace(source: Path, output: Path | None, scratch: Path):
    """Publish completed output only. ZIP input is always read in a separate tree."""
    if linked(source):
        raise MigrationError("Choose a source directory or ZIP directly, without a symlink.")
    source = source.resolve(strict=True)
    archive = source.is_file()
    if archive and not zipfile.is_zipfile(source):
        raise MigrationError("Source must be a directory or ZIP archive.")
    if output is None:
        if archive:
            root = scratch / "project"
            root.mkdir()
            extract(source, root)
            yield root
        else:
            yield source
        return
    if linked(output) or output.exists() or output.resolve().is_relative_to(source):
        raise MigrationError("Use a new output directory outside the source tree.")
    with tempfile.TemporaryDirectory(dir=output.parent, prefix=".cf-images-") as folder:
        root = Path(folder).resolve() / "project"
        if archive:
            root.mkdir()
            extract(source, root)
        else:
            _copy_tree(source, root)
        yield root
        if linked(output) or output.exists():
            raise MigrationError("Output directory appeared during migration.")
        root.rename(output)


def _stage(path: Path, data: bytes) -> Path:
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".cf-images-", delete=False) as tmp:
        staged = Path(tmp.name)
        try:
            tmp.write(data)
            tmp.flush()
            os.fsync(tmp.fileno())
            os.chmod(staged, path.stat().st_mode & 0o777)
        except BaseException:
            staged.unlink(missing_ok=True)
            raise
    return staged


def rewrite(root: Path, documents: list, urls: dict[str, str], backup: bool) -> Path | None:
    """Stage everything, then atomically replace each file with rollback on error."""
    if not documents:
        return None
    recovery = Path(tempfile.mkdtemp(prefix=".cf-images-backup-", dir=root.parent))
    staged = {}
    replaced = []
    keep = False
    try:
        for document in documents:
            relative = document.path
            original = read_file(root, relative, TEXT_LIMIT)
            if hashlib.sha256(original).digest() != document.version:
                raise MigrationError(f"Source changed during migration: {str(relative)!r}.")
            saved = recovery / relative
            saved.parent.mkdir(parents=True, exist_ok=True)
            saved.write_bytes(original)
            shutil.copymode(root / relative, saved)
            staged[relative] = _stage(root / relative, document.render(original, urls))

        for relative, pending in staged.items():
            if read_file(root, relative, TEXT_LIMIT) != (recovery / relative).read_bytes():
                raise MigrationError(f"Concurrent edit detected: {str(relative)!r}.")
            os.replace(pending, root / relative)
            replaced.append(relative)
        keep = backup
        return recovery if keep else None
    except BaseException:
        failed = False
        for relative in reversed(replaced):
            try:
                os.replace(recovery / relative, root / relative)
            except OSError:
                failed = True
        if failed:
            keep = True
            raise MigrationError(
                f"Rollback incomplete. Recover originals from {recovery}."
            ) from None
        raise
    finally:
        for pending in staged.values():
            pending.unlink(missing_ok=True)
        if not keep:
            shutil.rmtree(recovery)
