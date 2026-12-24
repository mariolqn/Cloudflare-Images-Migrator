"""Validate Cloudflare delivery URLs and issue short-lived bearer links."""

import hmac
import re
import time

VARIANT = re.compile(r"[A-Za-z0-9_-]{1,128}")
IMAGE_ID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
ORIGIN = "https://imagedelivery.net"
_DELIVERY = re.compile(
    rf"{re.escape(ORIGIN)}/[A-Za-z0-9_-]{{1,128}}/({IMAGE_ID.pattern})/({VARIANT.pattern})"
)


class MigrationError(Exception):
    """An operational failure with a message safe to show to the user."""


def delivery_url(result: dict, variant: str, private: bool) -> str:
    """Use the service's account hash and exact variant, including on cache hits."""
    image_id = result.get("id")
    if not isinstance(image_id, str) or not IMAGE_ID.fullmatch(image_id):
        raise MigrationError("Cloudflare did not return a generated image ID.")
    if result.get("requireSignedURLs", False) is not private:
        raise MigrationError(
            f"Cloudflare did not confirm the requested visibility for {image_id}. "
            "Check the image in the dashboard immediately."
        )
    variants = result.get("variants")
    if isinstance(variants, list):
        for url in variants:
            match = isinstance(url, str) and _DELIVERY.fullmatch(url)
            if match and match.groups() == (image_id, variant):
                return url
    raise MigrationError(f"No valid {variant!r} delivery URL for image {image_id}.")


def sign_url(url: str, signing_key: str, *, ttl: int = 300) -> str:
    """Sign a trusted, unsigned imagedelivery.net URL after authorizing the viewer.

    Use the Images signing key as supplied by Cloudflare. Do not expose the
    key to clients or accept arbitrary delivery URLs from a caller.
    """
    if not _DELIVERY.fullmatch(url):
        raise ValueError(
            "Expected an unsigned Cloudflare URL with a generated ID and named variant."
        )
    if not signing_key or not signing_key.strip():
        raise ValueError("An Images signing key is required.")
    if type(ttl) is not int or not 1 <= ttl <= 86400:
        raise ValueError("TTL must be between 1 and 86400 seconds.")
    target = f"{url.removeprefix(ORIGIN)}?exp={int(time.time()) + ttl}"
    signature = hmac.digest(signing_key.encode(), target.encode(), "sha256").hex()
    return f"{ORIGIN}{target}&sig={signature}"
