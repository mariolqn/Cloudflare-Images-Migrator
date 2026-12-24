"""Validate local bytes once per digest and prepare optional upload-only copies."""

import io
import re
from xml.etree.ElementTree import ParseError

from defusedxml import ElementTree
from defusedxml.common import DefusedXmlException
from PIL import Image, ImageOps

from .delivery import MigrationError

MAX_BYTES = 10_000_000
FORMATS = {
    ".jpg": "JPEG",
    ".jpeg": "JPEG",
    ".png": "PNG",
    ".gif": "GIF",
    ".webp": "WEBP",
    ".svg": "SVG",
}
QUALITY = {"conservative": 94, "balanced": 85, "aggressive": 75}
_SVG_ELEMENTS = {
    "svg",
    "title",
    "desc",
    "g",
    "defs",
    "path",
    "rect",
    "circle",
    "ellipse",
    "line",
    "polyline",
    "polygon",
    "text",
    "tspan",
    "clipPath",
    "mask",
    "linearGradient",
    "radialGradient",
    "stop",
    "symbol",
    "use",
}


def _validate_svg(data: bytes) -> None:
    """Accept simple, self-contained artwork only. This is not a sanitizer."""
    if len(data) > 1_000_000:
        raise MigrationError("SVG exceeds the 1 MB limit.")
    try:
        text = data.decode("utf-8-sig")
        root = ElementTree.fromstring(text, forbid_dtd=True)
    except (DefusedXmlException, ParseError, ValueError) as exc:
        raise MigrationError("Invalid SVG or forbidden XML declaration.") from exc
    namespace = "{http://www.w3.org/2000/svg}"
    if root.tag.removeprefix(namespace) != "svg" or "<?" in re.sub(r"^<\?xml\s.*?\?>", "", text):
        raise MigrationError("Expected a static SVG document.")
    for element in root.iter():
        if element.tag.removeprefix(namespace) not in _SVG_ELEMENTS:
            raise MigrationError("Unsupported SVG element. Only simple static artwork is allowed.")
        for key, value in element.items():
            name = key.rsplit("}", 1)[-1].lower()
            if (
                name.startswith("on")
                or name in {"style", "base", "src"}
                or "\\" in value
                or (name == "href" and not value.startswith("#"))
                or ("url" in value.lower() and not re.fullmatch(r"url\(#[\w.-]+\)", value))
            ):
                raise MigrationError("Unsupported SVG attribute or external link.")


def _has_metadata(image: Image.Image) -> bool:
    return (
        bool({"exif", "xmp", "photoshop", "comment", "iptc"} & image.info.keys())
        or bool(getattr(image, "text", {}))
        or any(marker in {"APP1", "APP13", "COM"} for marker, _ in getattr(image, "applist", []))
    )


def _encode(image: Image.Image, fmt: str, quality: int) -> bytes:
    # Apply EXIF orientation before dropping metadata. Preserve ICC color and alpha.
    options = {}
    if "icc_profile" in image.info:
        options["icc_profile"] = image.info["icc_profile"]
    clean = ImageOps.exif_transpose(image)
    if "transparency" in clean.info:
        clean = clean.convert("RGBA")
    clean.info.clear()
    if fmt == "JPEG":
        options.update(quality=quality, optimize=True, progressive=True)
    elif fmt == "WEBP":
        options.update(quality=quality, lossless=quality == 100)
    elif fmt == "PNG":
        options.update(optimize=True)
    output = io.BytesIO()
    clean.save(output, format=fmt, **options)
    return output.getvalue()


def prepare(data: bytes, fmt: str, optimization: str = "original") -> bytes:
    if not 0 < len(data) <= MAX_BYTES:
        raise MigrationError("An image is empty or exceeds 10 MB.")
    if fmt == "SVG":
        _validate_svg(data)
        return data
    try:
        with Image.open(io.BytesIO(data), formats=[fmt]) as image:
            if image.format != fmt:
                raise MigrationError("Image format does not match its extension.")
            image.verify()
        with Image.open(io.BytesIO(data), formats=[fmt]) as image:
            total = 0
            metadata = False
            for index in range(1001):
                try:
                    image.seek(index)
                except EOFError:
                    break
                area = image.width * image.height
                total += area
                if (
                    max(image.size) > 12_000
                    or area > 40_000_000
                    or total > 100_000_000
                    or index >= 1000
                ):
                    raise MigrationError("Image exceeds the dimension, pixel or frame limit.")
                image.load()
                metadata |= _has_metadata(image)
            if index > 1 or fmt == "GIF":
                if metadata:
                    raise MigrationError("Remove metadata from GIFs and animations before upload.")
                return data
            if not metadata and optimization == "original":
                return data
            encoded = _encode(image, fmt, QUALITY.get(optimization, 100))
            if not metadata and len(encoded) >= len(data):
                return data
            if len(encoded) > MAX_BYTES:
                raise MigrationError("Prepared image exceeds 10 MB.")
            return encoded
    except (OSError, ValueError, SyntaxError, OverflowError, Image.DecompressionBombError) as exc:
        raise MigrationError("Unreadable, oversized or mismatched image.") from exc
