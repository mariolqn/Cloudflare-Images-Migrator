import unittest
from email.utils import formatdate
from unittest.mock import patch

import httpx

from cloudflare_images_migrator import sign_url
from cloudflare_images_migrator.api import ImagesAPI, RateLimiter, retry_after
from cloudflare_images_migrator.delivery import MigrationError, delivery_url

UID = "12345678-1234-1234-1234-123456789012"
URL = f"https://imagedelivery.net/example-hash/{UID}/public"
RESULT = {"id": UID, "requireSignedURLs": True, "variants": [URL]}


class SigningTests(unittest.TestCase):
    @patch("cloudflare_images_migrator.delivery.time.time", return_value=1700000000.75)
    def test_worker_compatible_vector(self, _clock):
        # Independent vector generated with Node crypto over the URL path and exp query.
        expected = "4a4167b85292f6b465ea3ebf5ea8f60c38c666d5e3d9d0bdaa1f5692ddd2e70f"
        self.assertEqual(
            sign_url(URL, "example-signing-key"), f"{URL}?exp=1700000300&sig={expected}"
        )

    def test_signing_rejects_ambiguous_targets_and_expiries(self):
        for url in [
            URL + "?exp=1",
            URL + "#x",
            URL + "/extra",
            URL.replace("https", "http"),
            URL.replace(".net", ".net.example.org"),
            URL.replace(UID, ".."),
            URL + "\n",
        ]:
            with self.subTest(url=url), self.assertRaises(ValueError):
                sign_url(url, "key")
        for ttl in [0, -1, 86401, True, 1.1]:
            with self.assertRaises(ValueError):
                sign_url(URL, "key", ttl=ttl)
        with self.assertRaises(ValueError):
            sign_url(URL, " ")

    def test_exact_variant_and_visibility(self):
        urls = [URL.replace("public", "wide"), URL]
        self.assertEqual(delivery_url(RESULT | {"variants": urls}, "wide", True), urls[0])
        for override in [
            {"id": "custom"},
            {"requireSignedURLs": False},
            {"requireSignedURLs": "true"},
            {"variants": [URL + "?sig=no"]},
            {"variants": [URL.replace(UID, "a" * 36)]},
            {"variants": ["https://example.org"]},
            {"variants": None},
        ]:
            with self.subTest(override=override), self.assertRaises(MigrationError):
                delivery_url(RESULT | override, "public", True)


class TransportTests(unittest.TestCase):
    def api(self, *replies):
        replies = iter(replies)
        self.requests = []

        def handler(request):
            self.requests.append(request)
            response = next(replies)
            if isinstance(response, Exception):
                raise response
            return response

        api = ImagesAPI(
            "b" * 32,
            "test-token",
            workers=8,
            rate=3,
            retries=2,
            timeout=10,
            transport=httpx.MockTransport(handler),
        )
        self.addCleanup(api.close)
        return api

    def test_multipart_private_request_for_files_and_remote_urls(self):
        for kwargs in [
            {"file": ("file.png", b"content", "image/png")},
            {"url": "https://example.org/image.png"},
        ]:
            api = self.api(httpx.Response(200, json={"success": True, "result": RESULT}))
            self.assertEqual(api.upload("public", True, **kwargs), URL)
            (request,) = self.requests
            self.assertEqual(request.method, "POST")
            self.assertEqual(
                str(request.url),
                f"https://api.cloudflare.com/client/v4/accounts/{'b' * 32}/images/v1",
            )
            self.assertEqual(request.headers["Authorization"], "Bearer test-token")
            self.assertIn(b'name="requireSignedURLs"\r\n\r\ntrue', request.content)
            self.assertNotIn(b'name="id"', request.content)
            self.assertIn(f'name="{next(iter(kwargs))}"'.encode(), request.content)
            self.assertNotIn(b"test-token", request.content)

    def test_no_blind_post_retry_no_redirect_no_error_body_leak(self):
        for response in [
            httpx.Response(307, headers={"Location": "https://example.org"}),
            httpx.Response(500, text="sensitive"),
            httpx.Response(403, json={"errors": [{"code": 42, "message": "sensitive"}]}),
            httpx.Response(200, json={"success": False, "result": RESULT}),
            httpx.Response(200, text="sensitive"),
            httpx.ReadTimeout("sensitive"),
        ]:
            api = self.api(response)
            with self.assertRaises(MigrationError) as ctx:
                api.upload("public", True, url="https://example.org/photo")
            self.assertNotIn("sensitive", str(ctx.exception))
            self.assertEqual(len(self.requests), 1)

    def test_preflight_checks_all_variants_before_sending_images(self):
        for variants in [
            {"public": {}, "leaky": {"neverRequireSignedURLs": True}},
            {},
            {"public": None},
        ]:
            api = self.api(
                httpx.Response(200, json={"success": True, "result": {"variants": variants}})
            )
            with self.assertRaises(MigrationError):
                api.check_variants("public", True)
            self.assertEqual([r.method for r in self.requests], ["GET"])

    def test_retry_on_rate_limit(self):
        api = self.api(
            httpx.Response(429, headers={"Retry-After": "4"}),
            httpx.Response(200, json={"success": True, "result": RESULT}),
        )
        with patch.object(api.limiter, "pause") as pause:
            api.upload("public", True, url="https://example.org/test.png")
        pause.assert_called_once_with(4)
        self.assertEqual(len(self.requests), 2)

    def test_long_backoff_stops(self):
        api = self.api(httpx.Response(429, headers={"Retry-After": "300"}))
        with self.assertRaises(MigrationError):
            api.lookup(UID, "public", True)
        self.assertEqual(len(self.requests), 1)

    @patch("cloudflare_images_migrator.api.time.sleep")
    def test_retry_transient_get_and_handle_missing(self, sleep):
        api = self.api(httpx.Response(503), httpx.ConnectError("timeout"), httpx.Response(404))
        self.assertIsNone(api.lookup(UID, "public", True))
        self.assertEqual(sleep.call_count, 2)
        self.assertEqual(len(self.requests), 3)
        with self.assertRaises(MigrationError):
            api.lookup("../keys", "public", True)

    def test_backoff_supports_http_dates(self):
        with patch("cloudflare_images_migrator.api.time.time", return_value=1000):
            self.assertEqual(retry_after(formatdate(1010, usegmt=True), 0), 10)
            self.assertGreaterEqual(retry_after("invalid", 1), 1)

    def test_budget_and_shared_pause(self):
        now = [0.0]

        def advance(seconds):
            now[0] += seconds

        with (
            patch("cloudflare_images_migrator.api.time.monotonic", side_effect=lambda: now[0]),
            patch("cloudflare_images_migrator.api.time.sleep", side_effect=advance),
        ):
            limiter = RateLimiter(rate=2, burst=2)
            for _ in range(3):
                limiter.acquire()
            self.assertEqual(now[0], 0.5)
            limiter.pause(2)
            limiter.acquire()
            self.assertEqual(now[0], 2.5)
