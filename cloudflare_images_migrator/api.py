"""One bounded, thread-safe connection pool for a single Cloudflare account."""

import random
import re
import threading
import time
from email.utils import parsedate_to_datetime

import httpx

from .delivery import IMAGE_ID, MigrationError, delivery_url


class RateLimiter:
    """Allow an initial burst, then share a steady request budget and 429 pauses."""

    def __init__(self, rate: int, burst: int):
        self.rate = rate
        self.capacity = self.tokens = burst
        self.updated = time.monotonic()
        self.lock = threading.Lock()

    def pause(self, seconds: float) -> None:
        with self.lock:
            self.updated = max(self.updated, time.monotonic() + seconds)
            self.tokens = 1

    def acquire(self) -> None:
        while True:
            with self.lock:
                now = time.monotonic()
                if now >= self.updated:
                    refill = (now - self.updated) * self.rate
                    self.tokens = min(self.capacity, self.tokens + refill)
                    self.updated = now
                    if self.tokens >= 1:
                        self.tokens -= 1
                        return
                delay = self.updated - now + (1 - self.tokens) / self.rate
            time.sleep(delay)


def retry_after(header: str | None, attempt: int) -> float:
    delay = 0.5 * 2**attempt + random.uniform(0, 0.25)
    if header:
        try:
            if header.isdecimal():
                return max(delay, int(header))
            return max(delay, parsedate_to_datetime(header).timestamp() - time.time())
        except (ValueError, OverflowError, TypeError, OSError):
            pass
    return delay


class ImagesAPI:
    def __init__(
        self,
        account: str,
        token: str,
        *,
        workers: int,
        rate: int,
        retries: int,
        timeout: int,
        transport=None,
    ):
        if not re.fullmatch(r"[0-9a-fA-F]{32}", account):
            raise MigrationError(
                "Set CLOUDFLARE_ACCOUNT_ID to your 32-digit hexadecimal account ID."
            )
        if not re.fullmatch(r"[!-~]+", token):
            raise MigrationError("Set CLOUDFLARE_API_TOKEN to an Images API token.")
        self.endpoint = f"https://api.cloudflare.com/client/v4/accounts/{account}/images/v1"
        self.client = httpx.Client(
            headers={"Authorization": f"Bearer {token}"},
            timeout=httpx.Timeout(timeout, connect=min(10, timeout)),
            limits=httpx.Limits(max_connections=workers, max_keepalive_connections=workers),
            follow_redirects=False,
            trust_env=False,
            transport=transport,
        )
        self.limiter = RateLimiter(rate, workers)
        self.retries = retries

    def close(self) -> None:
        self.client.close()

    def _request(self, suffix: str = "", *, files=None, missing_ok=False) -> dict | None:
        method = "POST" if files else "GET"
        for attempt in range(self.retries + 1):
            self.limiter.acquire()
            try:
                response = self.client.request(method, self.endpoint + suffix, files=files)
            except httpx.TransportError as exc:
                # A lost response to a POST can mean a successful, billable upload.
                safe = method == "GET" or isinstance(
                    exc, (httpx.ConnectTimeout, httpx.ConnectError)
                )
                if not safe or attempt == self.retries:
                    raise MigrationError(
                        f"Cloudflare {method} failed ({type(exc).__name__})."
                    ) from None
                time.sleep(retry_after(None, attempt))
                continue

            status = response.status_code
            if missing_ok and status == 404:
                return None
            retryable = status == 429 or (method == "GET" and status in {500, 502, 503, 504})
            if retryable and attempt < self.retries:
                delay = retry_after(response.headers.get("Retry-After"), attempt)
                if delay > 60:
                    raise MigrationError(
                        "Cloudflare requested a long pause. Retry the migration later."
                    )
                if status == 429:
                    self.limiter.pause(delay)
                else:
                    time.sleep(delay)
                continue

            try:
                body = response.json()
            except (ValueError, RecursionError):
                body = None
            if isinstance(body, dict):
                if (
                    response.is_success
                    and body.get("success") is True
                    and isinstance(body.get("result"), dict)
                ):
                    return body["result"]
                errors = body.get("errors")
                if isinstance(errors, list) and errors and isinstance(errors[0], dict):
                    code = errors[0].get("code")
                    if type(code) is int:
                        raise MigrationError(
                            f"Cloudflare {method} failed (HTTP {status}, code {code})."
                        )
            # Never echo a response body. It can include original URLs or credentials.
            raise MigrationError(f"Unexpected Cloudflare {method} response (HTTP {status}).")
        raise AssertionError("unreachable")

    def check_variants(self, variant: str, private: bool) -> None:
        result = self._request("/variants")
        variants = result.get("variants")
        if not isinstance(variants, dict) or variant not in variants:
            raise MigrationError(
                f"Create the named variant {variant!r} in Cloudflare Images first."
            )
        if private:
            # Any always-public variant can expose the same image by ID.
            for settings in variants.values():
                if (
                    not isinstance(settings, dict)
                    or settings.get("neverRequireSignedURLs", False) is not False
                ):
                    raise MigrationError(
                        "Cannot guarantee private delivery. Check 'Always allow public access' "
                        "on every Cloudflare Images variant."
                    )

    def lookup(self, image_id: str, variant: str, private: bool) -> str | None:
        if not IMAGE_ID.fullmatch(image_id):
            raise MigrationError("Invalid image ID in the migration cache.")
        result = self._request(f"/{image_id}", missing_ok=True)
        if result is None:
            return None
        if result.get("id") != image_id:
            raise MigrationError("Cloudflare returned a different image ID than requested.")
        return delivery_url(result, variant, private)

    def upload(self, variant: str, private: bool, *, file=None, url: str | None = None) -> str:
        """Pass exactly one multipart source. Cloudflare generates the image ID."""
        if (file is None) == (url is None):
            raise ValueError("Pass exactly one upload source.")
        parts = {"requireSignedURLs": (None, "true" if private else "false")}
        if url is None:
            parts["file"] = file
        else:
            parts["url"] = (None, url)
        return delivery_url(self._request(files=parts), variant, private)
