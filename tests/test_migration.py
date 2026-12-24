import csv
import io
import json
import os
import tempfile
import threading
import unittest
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from functools import partial
from pathlib import Path
from unittest.mock import patch

import httpx
from PIL import Image

from cloudflare_images_migrator.api import ImagesAPI
from cloudflare_images_migrator.cli import main


def png(color):
    stream = io.BytesIO()
    Image.new("RGB", (4, 6), color).save(stream, "PNG")
    return stream.getvalue()


class ProjectTests(unittest.TestCase):
    def setUp(self):
        self.parent = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.parent / "project"
        self.root.mkdir()
        self.cache = self.parent / "cache.db"
        self.asset = self.root / "p.png"
        self.asset.write_bytes(png("red"))
        self.doc = self.root / "index.html"
        self.doc.write_text('<img src="p.png">')
        self.enterContext(
            patch.dict(
                os.environ,
                {
                    "CLOUDFLARE_ACCOUNT_ID": "a" * 32,
                    "CLOUDFLARE_API_TOKEN": "test-token",
                    "XDG_CACHE_HOME": str(self.parent),
                },
                clear=True,
            )
        )
        self.calls = []
        self.results = {}
        self.lock = threading.Lock()
        self.enterContext(
            patch(
                "cloudflare_images_migrator.cli.ImagesAPI",
                partial(ImagesAPI, transport=httpx.MockTransport(self.handler)),
            )
        )

    def handler(self, request):
        with self.lock:
            self.calls.append(request)
            return self.respond(request)

    def respond(self, request):
        last = request.url.path.split("/")[-1]
        if last == "variants":
            result = {"variants": {"public": {"neverRequireSignedURLs": False}, "thumb": {}}}
        elif request.method == "GET":
            if last not in self.results:
                return httpx.Response(404)
            result = self.results[last]
        else:
            uid = f"12345678-1234-1234-1234-{len(self.calls):012d}"
            private = b'name="requireSignedURLs"\r\n\r\ntrue' in request.content
            urls = [f"https://imagedelivery.net/hash/{uid}/{v}" for v in ("public", "thumb")]
            result = {"id": uid, "variants": urls, "requireSignedURLs": private}
            self.results[uid] = result
        return httpx.Response(200, json={"success": True, "result": result})

    def invoke(self, *args, source=True, expected=0):
        argv = ([str(self.root)] if source else []) + [str(a) for a in args]
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            try:
                code = main(argv)
            except SystemExit as exc:
                code = exc.code
        self.assertEqual(code, expected, out.getvalue() + err.getvalue())
        return out.getvalue() + err.getvalue()

    def apply(self, *args, **kwargs):
        return self.invoke("--apply", "--cache", self.cache, *args, **kwargs)

    def test_preview_without_credentials_or_persistent_side_effects(self):
        before = {p: p.read_bytes() for p in self.root.iterdir()}
        with patch.dict(os.environ, {}, clear=True):
            for flags in [[], ["--dry-run"], ["--private"]]:
                self.assertIn("1 unique", self.invoke(*flags, "--cache", self.cache))
        self.assertFalse(self.calls)
        self.assertEqual({p: p.read_bytes() for p in self.root.iterdir()}, before)
        self.assertEqual(list(self.parent.iterdir()), [self.root])
        with patch.dict(os.environ, {}, clear=True):
            self.apply(expected=1)
        self.assertFalse(self.calls)

    def test_span_rewrites_deduplication_and_idempotence(self):
        (self.root / "sub").mkdir()
        (self.root / "sub" / "p.png").write_bytes(png("blue"))
        (self.root / "duplicate.png").write_bytes(self.asset.read_bytes())
        other = self.root / "sub" / "page.md"
        other.write_text('![p](p.png) ![parent](../duplicate.png "title")')
        before = b'\xef\xbb\xbf<img src="./p.png?v=1" alt="p.png">\r\n<img src="p.png">'
        self.doc.write_bytes(before)
        self.doc.chmod(0o750)
        self.assertIn("Uploaded 2", self.apply("--workers", 1))
        first, second = [r["variants"][0] for r in self.results.values()]
        self.assertEqual(
            self.doc.read_bytes(),
            f'\ufeff<img src="{first}" alt="p.png">\r\n<img src="{first}">'.encode(),
        )
        self.assertEqual(other.read_text(), f'![p]({second}) ![parent]({first} "title")')
        if os.name != "nt":
            self.assertEqual(self.doc.stat().st_mode & 0o777, 0o750)
        (backup,) = self.parent.glob(".cf-images-backup-*")
        self.assertEqual((backup / "index.html").read_bytes(), before)
        self.assertFalse((backup / "p.png").exists())
        self.assertIn("0 unique", self.apply())
        self.assertEqual(len(self.calls), 3)
        self.assertFalse(any(c.method == "GET" and c.url.path.endswith("/v1") for c in self.calls))

    def test_private_rewrites_only_to_stable_route_and_unsigned_manifest(self):
        manifest = self.parent / "private.json"
        report = self.parent / "images.csv"
        self.apply(
            "--private-prefix",
            "/assets/photos",
            "--variant",
            "thumb",
            "--manifest",
            manifest,
            "--export-csv",
            report,
            "--no-backup",
        )
        (uid,) = self.results
        self.assertTrue(self.results[uid]["requireSignedURLs"])
        self.assertEqual(self.doc.read_text(), f'<img src="/assets/photos/{uid}/thumb">')
        self.assertFalse(list(self.parent.glob(".cf-images-backup-*")))
        url = f"https://imagedelivery.net/hash/{uid}/thumb"
        self.assertEqual(
            json.loads(manifest.read_text()),
            {"private": True, "images": {uid: {"url": url, "sources": ["p.png"], "references": 1}}},
        )
        self.assertEqual(
            list(csv.reader(report.read_text().splitlines()))[1], [uid, url, "True", "1"]
        )
        for path in [self.doc, manifest, report, self.cache]:
            self.assertNotIn(b"test-token", path.read_bytes())
            self.assertNotIn(b"?exp=", path.read_bytes())
        self.assertIn("0 unique", self.apply("--private-prefix", "/assets/photos"))

    def test_cli_signs_with_separate_key_and_ttl(self):
        url = "https://imagedelivery.net/hash/12345678-1234-1234-1234-123456789012/thumb"
        self.invoke("--sign-url", url, source=False, expected=1)
        with (
            patch.dict(os.environ, {"CLOUDFLARE_IMAGES_SIGNING_KEY": "test-key"}),
            patch("cloudflare_images_migrator.delivery.time.time", return_value=2000),
        ):
            out = self.invoke("--sign-url", url, "--ttl", 60, source=False)
            self.assertTrue(out.startswith(url + "?exp=2060&sig="))
            self.assertNotIn("test-key", out)
        self.assertFalse(self.calls)

    def test_cache_scoped_by_account_content_and_access_revalidates_variant(self):
        def upload(index, *flags):
            return self.apply(
                "--manifest-only", "--manifest", self.parent / f"m{index}.json", *flags
            )

        self.assertIn("Uploaded 1", upload(1))
        self.assertIn("reused 1", upload(2, "--variant", "thumb"))
        self.assertIn("Uploaded 1", upload(3, "--private"))
        self.assertIn("Uploaded 1", upload(4, "--account-id", "b" * 32))
        self.asset.write_bytes(png("blue"))
        self.assertIn("Uploaded 1", upload(5))
        self.results.clear()
        self.assertIn("Uploaded 1", upload(6))
        self.assertIn(
            "3 public, 1 private", self.invoke("--show-stats", "--cache", self.cache, source=False)
        )
        self.assertEqual(self.doc.read_text(), '<img src="p.png">')
        self.assertEqual(sum(c.method == "POST" for c in self.calls), 5)

    def test_private_cache_rejects_visibility_change(self):
        self.apply("--manifest-only", "--manifest", self.parent / "m.json", "--private")
        next(iter(self.results.values()))["requireSignedURLs"] = False
        self.apply("--private-prefix", "/auth", expected=1)
        self.assertEqual(self.doc.read_text(), '<img src="p.png">')
        self.assertEqual(sum(c.method == "POST" for c in self.calls), 1)

    def test_remote_policy_redacts_and_skips_queries(self):
        urls = [
            "https://cdn.example.org/avatar",
            "https://cdn.example.org/p.png?token=hidden",
            "https://cdn.example.org.evil.com/p.png",
            "http://cdn.example.org/p.png",
            "//cdn.example.org/p.png",
            "https://user@cdn.example.org/p.png",
            "https://cdn.example.org:443/p.png",
            "https://imagedelivery.net/hash/old/public",
            "data:image/png;base64,AAAA",
            "https://127.0.0.1/p.png",
        ]
        self.doc.write_text("".join(f'<img src="{u}">' for u in urls))
        self.assertIn("0 unique", self.invoke())
        manifest = self.parent / "m.json"
        out = self.apply("--allow-host", "cdn.example.org", "--manifest", manifest, "--verbose")
        self.assertNotIn("hidden", out)
        self.assertNotIn("cdn.example.org", manifest.read_text())
        self.assertNotIn("hidden", manifest.read_text())
        self.assertEqual(len(self.results), 1)
        self.assertIn(urls[0].encode(), self.calls[-1].content)
        for url in urls[1:]:
            self.assertIn(url, self.doc.read_text())
        self.assertNotIn("hidden", str(self.cache.read_bytes()))

    def test_invalid_or_missing_settings_fail_before_cloudflare(self):
        for flags in [
            ["--workers", "0"],
            ["--rate", "21"],
            ["--allow-host", "localhost"],
            ["--private"],
            ["--private-prefix", "//evil"],
            ["--web-root", "../foo"],
            ["--manifest-only"],
            ["--variant", "../other"],
        ]:
            self.apply(*flags, expected=2)
        config = self.parent / "settings.yaml"
        for value in ["apply: true", "api_token: private-value", "[]", "unknown: ["]:
            config.write_text(value)
            self.assertNotIn("private-value", self.apply("--config-file", config, expected=1))
        self.assertFalse(self.calls)

    def test_web_root_exclusions_config_and_cli_precedence(self):
        config = self.parent / "settings.yaml"
        config.write_text(
            "web_root: public\nfile_types: [html]\nbackup: false\nvariant: thumb\nexclude_dirs: [vendor]\n"
        )
        (self.root / "public").mkdir()
        self.asset.rename(self.root / "public" / "a b.png")
        self.doc.write_text('<img src="/a%20b.png">')
        for folder in [".hidden", "vendor", "node_modules"]:
            (self.root / folder).mkdir()
            (self.root / folder / "page.html").write_text('<img src="missing.png">')
        (self.root / "unused.css").write_text("url(missing.png)")
        out = self.apply("--strict", "--config-file", config, "--variant", "public")
        self.assertIn("Scanned 1 files", out)
        self.assertIn('/public"', self.doc.read_text())
        self.assertFalse(list(self.parent.glob(".cf-images-backup-*")))

    def test_partial_failure_preserves_project_and_allows_resume(self):
        original = '<img src="p.png"><img src="q.png">'
        self.doc.write_text(original)
        (self.root / "q.png").write_bytes(png("green"))
        respond = self.respond

        def fail_second(request):
            if len(self.calls) == 3:
                return httpx.Response(500, text="do-not-echo")
            return respond(request)

        report = self.parent / "report.json"
        with patch.object(self, "respond", fail_second):
            out = self.apply("--workers", 1, "--manifest", report, expected=1)
        self.assertFalse(report.exists())
        self.assertNotIn("do-not-echo", out)
        self.assertEqual(self.doc.read_text(), original)
        self.assertIn("Uploaded 1, reused 1", self.apply("--workers", 1))

    def test_safe_zip_and_output_copy_leave_originals_untouched(self):
        archive = self.parent / "project.zip"
        with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as z:
            for path in self.root.iterdir():
                z.write(path, path.name)
        before = archive.read_bytes()
        self.apply(archive, source=False)
        self.assertEqual(archive.read_bytes(), before)
        self.assertIn(
            "imagedelivery.net", (self.parent / "project_migrated" / "index.html").read_text()
        )
        output = self.parent / "new"
        self.apply("--output-dir", output)
        self.assertIn("imagedelivery.net", (output / "index.html").read_text())
        self.assertEqual(self.doc.read_text(), '<img src="p.png">')
        self.apply("--output-dir", output, expected=1)
        self.apply("--output-dir", self.root / "nested", expected=1)

    def test_strict_missing_and_invalid_image_abort_before_upload(self):
        self.doc.write_text('<img src="p.png"><img src="q.png">')
        self.apply("--strict", expected=1)
        (self.root / "q.png").write_bytes(b"not an image")
        self.apply(expected=1)
        self.assertFalse(self.calls)

    def test_refuses_symlinks_hardlinks_and_traversal(self):
        for path in ["../outside.png", "%2e%2e/outside.png", "%2E%2E%2Foutside.png"]:
            self.doc.write_text(f'<img src="{path}">')
            self.apply(expected=1)
        if os.name != "nt":
            outside = self.parent / "outside.png"
            self.asset.rename(outside)
            self.doc.write_text('<img src="p.png">')
            self.asset.symlink_to(outside)
            self.apply(expected=1)
            self.asset.unlink()
            self.asset.hardlink_to(outside)
            self.apply(expected=1)
        self.assertFalse(self.calls)

    def test_refuses_to_overwrite_reports(self):
        path = self.parent / "out.json"
        path.write_text("important")
        self.apply("--manifest", path, expected=1)
        self.assertEqual(path.read_text(), "important")
        self.apply("--manifest", self.root / "out.json", expected=1)
        self.assertFalse(self.calls)

    def test_changed_document_is_not_overwritten(self):
        respond = self.respond

        def edit(request):
            self.doc.write_text("concurrent edit")
            return respond(request)

        with patch.object(self, "respond", edit):
            self.apply(expected=1)
        self.assertEqual(self.doc.read_text(), "concurrent edit")

    def test_prepared_upload_strips_metadata_and_leaves_photo_untouched(self):
        photo = Image.new("RGB", (12, 20), "red")
        exif = photo.getexif()
        exif[270] = "sensitive"
        original = self.root / "portrait.jpg"
        photo.save(original, exif=exif)
        data = original.read_bytes()
        self.doc.write_text('<img src="portrait.jpg">')
        self.invoke("--verbose")
        self.assertFalse(self.calls)
        self.apply("--optimization-level", "balanced")
        self.assertEqual(original.read_bytes(), data)
        self.assertNotIn(b"sensitive", self.calls[-1].content)
        self.assertIn(b"image/jpeg", self.calls[-1].content)

    def test_legacy_token_flag_does_not_echo_secret(self):
        out = self.invoke("--api-token", "dummy-token", expected=2)
        self.assertNotIn("dummy-token", out)

    def test_strict_private_mode_flags_existing_cloudflare_references(self):
        self.doc.write_text('<img src="https://imagedelivery.net/hash/old/public">')
        out = self.apply("--strict", "--private-prefix", "/images", expected=1)
        self.assertIn("visibility unchanged", out)
        self.assertFalse(self.calls)

    def test_manifest_preserves_all_source_aliases(self):
        (self.root / "copy.png").write_bytes(self.asset.read_bytes())
        self.doc.write_text('<img src="p.png"><img src="copy.png"><img src="p.png">')
        manifest = self.parent / "map.json"
        self.apply("--manifest-only", "--manifest", manifest)
        (record,) = json.loads(manifest.read_text())["images"].values()
        self.assertEqual(record["sources"], ["p.png", "copy.png"])
        self.assertEqual(record["references"], 3)
        self.assertEqual(len(self.results), 1)

    def test_copy_and_cache_must_not_collide(self):
        self.apply("--manifest", self.cache, expected=1)
        self.apply(
            "--output-dir",
            self.parent / "target",
            "--manifest",
            self.parent / "target" / "map.json",
            expected=1,
        )
        self.assertFalse(self.calls)

    def test_bounds_upload_concurrency_and_counts_unique_assets(self):
        barrier = threading.Barrier(2, timeout=5)
        active = peak = 0
        urls = []
        for index in range(4):
            asset = self.root / f"{index}.png"
            asset.write_bytes(png((index, 0, 0)))
            urls.extend([f'<img src="{asset.name}">'] * 50)
        self.doc.write_text("".join(urls))

        def concurrent(request):
            nonlocal active, peak
            if request.method == "POST":
                with self.lock:
                    active += 1
                    peak = max(peak, active)
                barrier.wait()
                with self.lock:
                    active -= 1
            return self.handler(request)

        api = partial(ImagesAPI, transport=httpx.MockTransport(concurrent))
        with patch("cloudflare_images_migrator.cli.ImagesAPI", api):
            self.apply("--workers", 2, "--rate", 20)
        self.assertEqual(peak, 2)
        self.assertEqual(len(self.results), 4)
        self.assertEqual(self.doc.read_text().count("imagedelivery.net/"), 200)

    def test_preview_and_explicit_cache_do_not_need_a_home_directory(self):
        with (
            patch.dict(os.environ, {}, clear=True),
            patch.object(Path, "home", side_effect=RuntimeError),
        ):
            self.invoke()
            self.invoke("--show-stats", "--cache", self.cache, source=False)
            self.invoke("--show-stats", "--no-cache", source=False)
            self.assertIn("--no-cache", self.invoke("--show-stats", source=False, expected=1))
