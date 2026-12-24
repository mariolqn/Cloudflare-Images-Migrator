"""Locate source spans without reserializing markup or changing whitespace."""

import html
import re
from dataclasses import dataclass
from html.parser import HTMLParser

MARKUP = {".html", ".htm", ".xhtml", ".xml"}
STYLES = {".css", ".scss", ".sass", ".less"}
MARKDOWN = {".md", ".markdown", ".mdown", ".mkd"}
SCRIPTS = {".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"}
DATA = {".json", ".yaml", ".yml"}
EXTENSIONS = MARKUP | STYLES | MARKDOWN | SCRIPTS | DATA


@dataclass(frozen=True, slots=True)
class Reference:
    start: int
    end: int
    value: str


_QUOTED = r""""(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'"""
_CSS = re.compile(
    rf"/\*.*?(?:\*/|\Z)|{_QUOTED}|\burl\(\s*(?P<url>{_QUOTED}|[^()'\"\s]+)\s*\)",
    re.I | re.S,
)
_ATTRIBUTE = re.compile(
    r"""\s(?P<name>[^\s=/>]+)\s*=\s*(?:"(?P<double>[^"]*)"|'(?P<single>[^']*)'|(?P<bare>[^\s>]+))"""
)
_SRCSET = re.compile(r"(?P<url>[^\s,]+)(?:\s+[^,]*)?(?:,|$)")
_MARKDOWN_IMAGE = re.compile(
    r"""(?<!\\)!\[[^\]\n]*\]\(\s*(?:<(?P<angle>[^>\n]+)>|(?P<url>[^()\s]+))"""
    r"""(?:[ \t]+(?:"[^"\n]*"|'[^'\n]*'))?\s*\)"""
)
_LABEL = re.compile(r"!\[([^\]\n]*)\]\[([^\]\n]*)\]")
_DEFINITION = re.compile(r"^ {0,3}\[([^\]\n]+)\]:[ \t]*<?([^>\s]+)", re.M)
_SCRIPT = re.compile(
    rf"//[^\n]*|/\*.*?(?:\*/|\Z)|(?P<literal>{_QUOTED}|\x60(?:\\.|[^\x60\\])*\x60)", re.S
)
_MODULE = re.compile(r"(?:\bfrom|\bimport|\b(?:require|import)\s*\()\s*$")
_YAML = re.compile(rf"#[^\n]*|(?P<literal>{_QUOTED})")


def _css(text: str, offset: int = 0):
    for match in _CSS.finditer(text):
        value = match["url"]
        if value:
            quoted = value[0] in "\"'"
            start = offset + match.start("url") + int(quoted)
            end = offset + match.end("url") - int(quoted)
            yield Reference(start, end, value[1:-1] if quoted else value)


class MarkupParser(HTMLParser):
    """Use the tokenizer's offsets, keeping raw attributes for exact edits."""

    def __init__(self, text: str):
        super().__init__(convert_charrefs=False)
        self.lines = [0] + [m.end() for m in re.finditer("\n", text)]
        self.refs = []
        self.in_style = False
        self.ignored = 0

    def position(self) -> int:
        line, col = self.getpos()
        return self.lines[line - 1] + col

    def handle_starttag(self, tag, attrs):
        if tag in {"code", "pre", "textarea"}:
            self.ignored += 1
        if self.ignored:
            return
        self.in_style = tag == "style"
        for attr in _ATTRIBUTE.finditer(self.get_starttag_text()):
            name = attr["name"].lower()
            group = attr.lastgroup
            start = self.position() + attr.start(group)
            value = attr[group]
            if name == "style":
                self.refs.extend(_css(value, start))
            elif tag in {"img", "source"} and name == "srcset":
                if "data:" in value.lower():
                    continue
                for part in _SRCSET.finditer(value):
                    self.refs.append(
                        Reference(
                            start + part.start("url"),
                            start + part.end("url"),
                            html.unescape(part["url"]),
                        )
                    )
            elif (
                (tag in {"img", "source", "input"} and name in {"src", "data-src"})
                or (tag == "video" and name == "poster")
                or (tag == "image" and name in {"href", "xlink:href"})
            ):
                self.refs.append(Reference(start, start + len(value), html.unescape(value)))

    def handle_endtag(self, tag):
        if tag in {"code", "pre", "textarea"}:
            self.ignored = max(0, self.ignored - 1)
        if tag == "style":
            self.in_style = False

    def handle_data(self, data):
        if self.in_style and not self.ignored:
            self.refs.extend(_css(data, self.position()))


def _markdown(text: str) -> str:
    """Blank code examples while preserving every source offset."""
    lines = []
    fence = ""
    for line in text.splitlines(keepends=True):
        stripped = line.lstrip(" ")
        marker = re.match(r"\x60{3,}|~{3,}", stripped)
        if fence:
            if stripped.startswith(fence) and not stripped.rstrip().strip(fence[0]):
                fence = ""
        elif marker:
            fence = marker[0]
        elif not line.startswith(("    ", "\t")):
            lines.append(re.sub(r"(\x60+)[^\x60\n]*\1", lambda m: " " * len(m[0]), line))
            continue
        lines.append(re.sub(r"[^\r\n]", " ", line))
    return "".join(lines)


def _literals(text: str, suffix: str):
    if suffix in SCRIPTS:
        pattern = _SCRIPT
    elif suffix == ".json":
        pattern = re.compile(r'(?P<literal>"(?:\\.|[^"\\])*")')
    else:
        pattern = _YAML
    for match in pattern.finditer(text):
        if not match["literal"]:
            continue
        start, end = match.span()
        value = text[start + 1 : end - 1]
        if "\\" in value or "\n" in value or "${" in value:
            continue
        if re.match(r"\s*:", text[end : end + 256]):
            continue  # Object keys
        if suffix in SCRIPTS:
            before = text[max(0, start - 256) : start].rstrip()
            after = text[end : end + 256].lstrip()
            if _MODULE.search(before) or before.endswith("+") or after.startswith("+"):
                continue  # Bundler imports and fragments of computed strings
        yield Reference(start + 1, end - 1, value)


def references(text: str, suffix: str) -> list[Reference]:
    if suffix in STYLES:
        return list(_css(text))
    if suffix in SCRIPTS | DATA:
        return list(_literals(text, suffix))
    if suffix in MARKDOWN:
        text = _markdown(text)
        text = re.sub(
            r"<!--.*?(?:-->|\Z)", lambda m: re.sub(r"[^\r\n]", " ", m[0]), text, flags=re.S
        )
    parser = MarkupParser(text)
    parser.feed(text)
    parser.close()
    refs = parser.refs
    if suffix in MARKDOWN:
        for match in _MARKDOWN_IMAGE.finditer(text):
            group = match.lastgroup
            refs.append(Reference(*match.span(group), match[group]))
        labels = {(m[2] or m[1]).casefold() for m in _LABEL.finditer(text)}
        for match in _DEFINITION.finditer(text):
            if match[1].casefold() in labels:
                refs.append(Reference(*match.span(2), match[2]))
    return sorted(refs, key=lambda ref: ref.start)
