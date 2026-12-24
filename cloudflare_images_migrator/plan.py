"""Build and validate a deterministic migration plan before accessing Cloudflare."""

import hashlib
import os
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote, urlsplit

from .delivery import MigrationError
from .filesystem import TEXT_LIMIT, linked, read_file
from .images import FORMATS, MAX_BYTES, prepare
from .references import DATA, SCRIPTS, Reference, references

EXCLUDED = {
    "node_modules",
    "__pycache__",
    "venv",
    "env",
    "dist",
    "build",
    "target",
    "coverage",
}
HOST = re.compile(r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}")


@dataclass(frozen=True, slots=True)
class Asset:
    key: str
    source: Path | str
    prepared: Path | None = None

    def upload(self, root: Path, api, variant: str, private: bool) -> str:
        if isinstance(self.source, str):
            return api.upload(variant, private, url=self.source)
        if self.prepared:
            data = read_file(self.prepared.parent, Path(self.prepared.name), MAX_BYTES)
        else:
            data = read_file(root, self.source, MAX_BYTES)
        if hashlib.sha256(data).hexdigest() != self.key:
            raise MigrationError(f"Image changed during migration: {str(self.source)!r}.")
        fmt = FORMATS[self.source.suffix.lower()].lower()
        mime = "image/svg+xml" if fmt == "svg" else f"image/{fmt}"
        return api.upload(variant, private, file=(f"image.{fmt}", data, mime))


@dataclass
class Document:
    path: Path
    version: bytes
    edits: list[tuple[int, int, str]] = field(default_factory=list)

    def render(self, original: bytes, urls: dict[str, str]) -> bytes:
        text = original.decode("utf-8")
        cursor = 0
        parts = []
        for start, end, key in self.edits:
            parts.extend((text[cursor:start], urls[key]))
            cursor = end
        parts.append(text[cursor:])
        return "".join(parts).encode("utf-8")


@dataclass
class Plan:
    documents: list[Document] = field(default_factory=list)
    assets: dict[str, Asset] = field(default_factory=dict)
    sources: dict[str, list[str]] = field(default_factory=dict)
    skipped: Counter = field(default_factory=Counter)
    scanned: int = 0

    def summary(self) -> str:
        count = sum(len(doc.edits) for doc in self.documents)
        return (
            f"Scanned {self.scanned} files. Planned {count} references in "
            f"{len(self.documents)} files, {len(self.assets)} unique images."
        )


def _walk_error(error):
    raise error


def source_files(root: Path, extensions: set[str], excluded: set[str]):
    for directory, dirs, files in os.walk(root, onerror=_walk_error):
        parent = Path(directory)
        dirs[:] = sorted(
            d
            for d in dirs
            if not d.startswith(".") and d.casefold() not in excluded and not linked(parent / d)
        )
        for name in sorted(files):
            path = parent / name
            if not name.startswith(".") and path.suffix.lower() in extensions and not linked(path):
                yield path.relative_to(root)


class Planner:
    def __init__(self, root: Path, scratch: Path, options):
        self.root = root
        self.scratch = scratch
        self.options = options
        self.excluded = EXCLUDED | set(options.exclude_dirs)
        self.plan = Plan()
        self.paths: dict[Path, str] = {}
        self.digests: dict[tuple[str, str], str] = {}

    def _local(self, relative: Path) -> str | None:
        if relative in self.paths:
            return self.paths[relative]
        fmt = FORMATS[relative.suffix.lower()]
        if fmt == "SVG" and not self.options.allow_svg:
            self.plan.skipped["SVG disabled"] += 1
            return None
        try:
            data = read_file(self.root, relative, MAX_BYTES)
        except FileNotFoundError:
            self.plan.skipped["missing local file"] += 1
            return None
        digest = hashlib.sha256(data).hexdigest()
        identity = (digest, fmt)
        if identity not in self.digests:
            try:
                payload = prepare(data, fmt, self.options.optimization_level)
            except MigrationError as exc:
                raise MigrationError(f"{str(relative)!r}: {exc}") from exc
            key = digest if payload is data else hashlib.sha256(payload).hexdigest()
            if key not in self.plan.assets:
                spool = None
                if payload is not data:
                    spool = self.scratch / key
                    spool.write_bytes(payload)
                self.plan.assets[key] = Asset(key, relative, spool)
            self.digests[identity] = key
        self.plan.sources.setdefault(self.digests[identity], []).append(relative.as_posix())
        self.paths[relative] = self.digests[identity]
        return self.paths[relative]

    def _resolve(self, doc: Path, ref: Reference) -> str | None:
        value = ref.value
        if (
            not value
            or len(value) > 4096
            or value != value.strip()
            or any(c in value for c in "\\{}\0\r\n\t")
            or value.startswith("#")
        ):
            return None
        try:
            url = urlsplit(value)
            path = unquote(url.path, errors="strict")
        except ValueError:
            self.plan.skipped["invalid URL"] += 1
            return None
        if url.hostname == "imagedelivery.net" and self.options.private:
            self.plan.skipped["existing Cloudflare URL, visibility unchanged"] += 1
            return None
        if url.scheme.lower() in {"data", "blob"} or url.hostname == "imagedelivery.net":
            return None
        supported = Path(path).suffix.lower() in FORMATS
        if not supported and doc.suffix.lower() in SCRIPTS | DATA:
            return None
        if url.netloc or url.scheme or value.startswith("//"):
            if (
                url.scheme != "https"
                or url.netloc.lower() not in self.options.allow_host
                or not HOST.fullmatch(url.netloc.lower())
                or url.query
                or url.fragment
                or any(c.isspace() for c in value)
            ):
                self.plan.skipped["remote URL outside policy"] += 1
                return None
            key = "url:" + hashlib.sha256(value.encode()).hexdigest()
            self.plan.assets.setdefault(key, Asset(key, value))
            self.plan.sources.setdefault(key, [key])
            return key
        if not supported:
            return None
        if url.fragment or ":" in path or "\\" in path or any(ord(c) < 32 for c in path):
            self.plan.skipped["unsupported local reference"] += 1
            return None
        base = self.options.web_root if path.startswith("/") else doc.parent
        parts = list(base.parts)
        floor = len(parts) if path.startswith("/") else 0
        for part in path.split("/"):
            if part in {"", "."}:
                continue
            if part == "..":
                if len(parts) <= floor:
                    raise MigrationError(f"An image in {str(doc)!r} escapes its allowed root.")
                parts.pop()
            elif part.startswith(".") or part.casefold() in self.excluded:
                self.plan.skipped["excluded path"] += 1
                return None
            else:
                parts.append(part)
        return self._local(Path(*parts))

    def build(self) -> Plan:
        for path in source_files(self.root, self.options.file_types, self.excluded):
            self.plan.scanned += 1
            raw = read_file(self.root, path, TEXT_LIMIT)
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError:
                self.plan.skipped["non-UTF-8 file"] += 1
                continue
            document = Document(path, hashlib.sha256(raw).digest())
            resolved = {}
            for ref in references(text, path.suffix.lower()):
                key = resolved.get(ref.value)
                if key is None:
                    key = self._resolve(path, ref)
                    if key is not None:
                        resolved[ref.value] = key
                if key is not None:
                    if document.edits and ref.start < document.edits[-1][1]:
                        raise MigrationError(f"Ambiguous image references in {str(path)!r}.")
                    document.edits.append((ref.start, ref.end, key))
            if document.edits:
                self.plan.documents.append(document)
        return self.plan
