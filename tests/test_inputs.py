import hashlib
import io
import os
import stat
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from PIL import Image, PngImagePlugin

from cloudflare_images_migrator.delivery import MigrationError
from cloudflare_images_migrator.filesystem import extract, rewrite
from cloudflare_images_migrator.images import prepare
from cloudflare_images_migrator.plan import Document
from cloudflare_images_migrator.references import references


class ReferenceTests(unittest.TestCase):
    def assert_locations(self, extension, text, values):
        refs = references(text, extension)
        self.assertEqual([r.value for r in refs], values)
        self.assertEqual([text[r.start : r.end] for r in refs], values)

    def test_html_style_poster_and_srcset(self):
        self.assert_locations(
            ".html",
            """<style>.photo {background: url('a.png')}</style>
        <!-- <img src="old.png"> -->
        <img src=b.jpg alt="b.jpg" srcset="c.png 1x, d.png 2x">
        <video poster="e.jpg"></video><div style="background:url(f.jpg)"></div>
        <pre><img src="old.png"></pre><script>let art = 'old.png'</script>""",
            ["a.png", "b.jpg", "c.png", "d.png", "e.jpg", "f.jpg"],
        )

    def test_css_comments_and_quoted_strings(self):
        self.assert_locations(
            ".scss",
            """/* url(no.png) */ .x{content:'url(no.png)';
            background:URL("images/my cat.png"),url(/small.jpg)}""",
            ["images/my cat.png", "/small.jpg"],
        )

    def test_markdown_titles_links_and_examples(self):
        text = """[link](a.png) ![title](img.png "title") ![a][hero]
[hero]: example.jpg 'caption'
![b](<my picture.png>)
\x60![sample](no.jpg)\x60
~~~html
<img src="no.png">
~~~
<img src="other.png">"""
        self.assert_locations(
            ".md", text, ["img.png", "example.jpg", "my picture.png", "other.png"]
        )

    def test_data_and_script_literals(self):
        self.assert_locations(
            ".tsx",
            """// 'a.png'
import logo from './module.png'
const url = 'b.png'; const c = require('mod.png'); /* "d.png" */
const image = <img src={"e.jpg"} />;""",
            ["b.png", "e.jpg"],
        )
        self.assert_locations(".json", '{"key.png": "keep.jpg"}', ["keep.jpg"])
        self.assert_locations(".yaml", 'path: "keep.jpg" # "ignore.png"', ["keep.jpg"])


class ImageTests(unittest.TestCase):
    def test_exif_orientation_and_gps_removal_preserve_original(self):
        photo = Image.new("RGB", (4, 8), "red")
        exif = photo.getexif()
        exif[274] = 6
        exif[270] = "sensitive"
        exif[34853] = {1: "N", 2: (1.0, 2.0, 3.0)}
        buf = io.BytesIO()
        photo.save(buf, "JPEG", exif=exif)
        data = buf.getvalue()
        clean = prepare(data, "JPEG")
        self.assertNotIn(b"sensitive", clean)
        self.assertIn(b"sensitive", data)
        with Image.open(io.BytesIO(clean)) as image:
            self.assertEqual(image.size, (8, 4))
            self.assertFalse(image.getexif())

    def test_png_text_removal_keeps_alpha(self):
        image = Image.new("RGBA", (4, 8), (9, 8, 7, 0))
        info = PngImagePlugin.PngInfo()
        info.add_text("Description", "sensitive")
        output = io.BytesIO()
        image.save(output, "PNG", pnginfo=info)
        clean = prepare(output.getvalue(), "PNG")
        with Image.open(io.BytesIO(clean)) as new:
            self.assertEqual(new.getpixel((0, 0)), (9, 8, 7, 0))
            self.assertNotIn("Description", new.info)

    def test_animation_is_not_flattened(self):
        frames = [Image.new("RGB", (8, 8), c) for c in ("red", "blue")]
        output = io.BytesIO()
        frames[0].save(output, "GIF", save_all=True, append_images=frames[1:])
        data = output.getvalue()
        self.assertIs(prepare(data, "GIF", "aggressive"), data)

    def test_invalid_bytes_extension_and_dimensions(self):
        cases = [b"not a photo", b"", b"X" * 10_000_001]
        for fmt, size in [("PNG", (12001, 1)), ("JPEG", (5, 5))]:
            output = io.BytesIO()
            Image.new("RGB", size).save(output, fmt)
            cases.append(output.getvalue())
        for data in cases:
            with self.assertRaises(MigrationError):
                prepare(data, "PNG")

    def test_svg_static_subset(self):
        safe = b'<svg xmlns="http://www.w3.org/2000/svg"><path d="M1 0"/></svg>'
        self.assertEqual(prepare(safe, "SVG"), safe)
        for unsafe in [
            b"<svg><script/></svg>",
            b'<svg onload="x"/>',
            b"<!DOCTYPE svg><svg/>",
            b'<svg><use href="https://example.org/x"/></svg>',
            b"<html/>",
            b"<svg",
            b'<svg><path fill="url(https://example.org/x)"/></svg>',
        ]:
            with self.assertRaises(MigrationError):
                prepare(unsafe, "SVG")


class FilesystemTests(unittest.TestCase):
    def setUp(self):
        self.parent = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.parent / "site"
        self.root.mkdir()

    def test_zip_rejects_unsafe_names_links_and_collisions_before_writing(self):
        archive = self.parent / "input.zip"
        link = zipfile.ZipInfo("link")
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        for name in ["../bad", "/bad", "drive:file", "dir\\bad", "Ok", "NUL.txt", link]:
            with self.subTest(name=name):
                # zipfile normalizes backslashes to slashes when writing on Windows.
                # Set the member name after construction to preserve the on-disk input.
                item = zipfile.ZipInfo()
                if isinstance(name, str):
                    item.filename = name
                else:
                    item = name
                with zipfile.ZipFile(archive, "w") as z:
                    z.writestr("ok", "content")
                    z.writestr(item, "ignored")
                self.assertIn(item.filename.encode(), archive.read_bytes())
                with self.assertRaises(MigrationError):
                    extract(archive, self.root)
                self.assertFalse(list(self.root.iterdir()))
        self.assertFalse((self.parent / "bad").exists())

    def test_zip_size_and_entry_limits(self):
        archive = self.parent / "input.zip"
        with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as z:
            z.writestr("file", "x" * 10000)
        for key, limit in [("ZIP_ENTRIES", 0), ("ZIP_LIMIT", 500)]:
            with (
                patch("cloudflare_images_migrator.filesystem." + key, limit),
                self.assertRaises(MigrationError),
            ):
                extract(archive, self.root)

    def test_replace_failure_rolls_back_and_cleans_staging(self):
        original = b"abc"
        docs = [
            Document(Path(name), hashlib.sha256(original).digest(), [(0, 2, "k")])
            for name in ["a.html", "b.html"]
        ]
        for doc in docs:
            (self.root / doc.path).write_bytes(original)
        replace = os.replace

        def fail_second(src, dst):
            if dst.name == "b.html":
                raise PermissionError("locked")
            replace(src, dst)

        with (
            patch("cloudflare_images_migrator.filesystem.os.replace", fail_second),
            self.assertRaises(PermissionError),
        ):
            rewrite(self.root, docs, {"k": "URL"}, False)
        self.assertEqual([p.read_bytes() for p in self.root.iterdir()], [original] * 2)
        self.assertEqual(list(self.parent.iterdir()), [self.root])
