import base64
import binascii
import importlib.util
import json
import logging
import time
from io import BytesIO
from typing import Any
from urllib.parse import quote

import httpx
from PIL import Image

from app.config import get_settings
from app.services.background_removal import RembgProvider

logger = logging.getLogger(__name__)

PROMPT = (
    "Retouch image 0 into a studio product photo. This is the same physical item: keep its "
    "exact shape, viewpoint, angle, colors, fabric, seams, pockets, labels, logos, prints and "
    "lettering, letter by letter. Only smooth out wrinkles, even out the lighting and keep a "
    "pure white background with a soft shadow. Do not redesign, replace, rotate or add anything."
)

CLOUDFLARE_API_BASE = "https://api.cloudflare.com/client/v4/accounts"
FLUX_MODEL_PATH = "/ai/run/@cf/black-forest-labs/flux-2-klein-9b"
OUTPUT_SIDE = 1024
INPUT_MAX_SIDE = 511
# Empty margin around the subject on each side, as a share of its longer side.
INPUT_MARGIN_RATIO = 0.1
REQUEST_TIMEOUT_SECONDS = 120
MAX_RESPONSE_BYTES = 20 * 1024 * 1024
MAX_OUTPUT_PIXELS = 2048 * 2048
RESULT_IMAGE_FORMATS = ("PNG", "JPEG", "WEBP")

QUOTA_ERROR_CODES = frozenset({3036, 4006})
BLOCKED_ERROR_CODE = 3030


class StudioPhotoError(Exception):
    """A studio photo failure. `code` is one of quota, blocked, network or failed."""

    def __init__(self, code: str, message: str = ""):
        super().__init__(message or code)
        self.code = code


def is_available() -> bool:
    settings = get_settings()
    return (
        settings.studio_photo_provider == "cloudflare"
        and bool(settings.studio_photo_account_id)
        and bool(settings.studio_photo_api_token)
        # Checked without importing rembg: it is an optional extra and heavy to load.
        and importlib.util.find_spec("rembg") is not None
    )


def prepare_input(image: Image.Image) -> Image.Image:
    """Cut the subject out, centre it on a white square and fit it to the model input size."""
    cutout = RembgProvider(model=get_settings().bg_removal_model).remove(image).convert("RGBA")
    box = cutout.getchannel("A").getbbox()
    if box is None:
        raise StudioPhotoError("failed", "no subject found in the photo")

    subject = cutout.crop(box)
    margin = round(max(subject.size) * INPUT_MARGIN_RATIO)
    side = max(subject.size) + 2 * margin
    canvas = Image.new("RGBA", (side, side), (255, 255, 255, 255))
    canvas.alpha_composite(subject, ((side - subject.width) // 2, (side - subject.height) // 2))
    rgb = canvas.convert("RGB")
    if side > INPUT_MAX_SIDE:
        rgb = rgb.resize((INPUT_MAX_SIDE, INPUT_MAX_SIDE), Image.Resampling.LANCZOS)
    return rgb


class CloudflareStudioPhotoProvider:
    def __init__(
        self,
        account_id: str,
        api_token: str,
        transport: httpx.BaseTransport | None = None,
    ):
        self.account_id = account_id
        self.api_token = api_token
        self._transport = transport

    def generate(self, image: Image.Image) -> Image.Image:
        """Send the prepared photo to the model and return the result as RGB.

        Errors never carry the API token: the exception messages are fixed strings
        and nothing here logs the request or the headers.
        """
        url = f"{CLOUDFLARE_API_BASE}/{quote(self.account_id, safe='')}{FLUX_MODEL_PATH}"
        source = BytesIO()
        image.save(source, format="PNG")
        source.seek(0)
        files = {"input_image_0": ("input.png", source, "image/png")}
        data = {"prompt": PROMPT, "width": str(OUTPUT_SIDE), "height": str(OUTPUT_SIDE)}
        headers = {"Authorization": f"Bearer {self.api_token}"}

        # Total deadline, checked each time a block of the response arrives.
        deadline = time.monotonic() + REQUEST_TIMEOUT_SECONDS
        try:
            with (
                httpx.Client(
                    transport=self._transport,
                    timeout=REQUEST_TIMEOUT_SECONDS,
                    headers=headers,
                ) as client,
                client.stream("POST", url, data=data, files=files) as response,
            ):
                status_code = response.status_code
                body = _read_capped(response, deadline)
        except httpx.TransportError:
            raise StudioPhotoError("network", "provider unreachable") from None

        payload = _parse_json(body)
        if status_code == 429:
            raise StudioPhotoError("quota", "provider quota exceeded")
        codes = _error_codes(payload)
        if codes & QUOTA_ERROR_CODES:
            raise StudioPhotoError("quota", "provider quota exceeded")
        if BLOCKED_ERROR_CODE in codes:
            raise StudioPhotoError("blocked", "provider refused the photo")
        if not 200 <= status_code < 300 or not isinstance(payload, dict):
            raise StudioPhotoError("failed", f"provider returned HTTP {status_code}")
        if payload.get("success") is not True:
            raise StudioPhotoError("failed", "provider reported failure")
        return _decode_image(payload)


def _read_capped(response: httpx.Response, deadline: float) -> bytes:
    chunks: list[bytes] = []
    total = 0
    for chunk in response.iter_bytes():
        if time.monotonic() >= deadline:
            raise StudioPhotoError("network", "provider timed out")
        total += len(chunk)
        if total > MAX_RESPONSE_BYTES:
            raise StudioPhotoError("failed", "provider response too large")
        chunks.append(chunk)
    return b"".join(chunks)


def _parse_json(body: bytes) -> Any:
    try:
        return json.loads(body)
    except ValueError:
        return None


def _error_codes(payload: Any) -> set[int]:
    if not isinstance(payload, dict) or not isinstance(payload.get("errors"), list):
        return set()
    return {
        entry["code"]
        for entry in payload["errors"]
        if isinstance(entry, dict) and isinstance(entry.get("code"), int)
    }


def _decode_image(payload: dict[str, Any]) -> Image.Image:
    result = payload.get("result")
    encoded = result.get("image") if isinstance(result, dict) else None
    if not isinstance(encoded, str):
        raise StudioPhotoError("failed", "provider returned no image")
    try:
        raw = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError):
        raise StudioPhotoError("failed", "provider returned invalid base64") from None

    try:
        probe = Image.open(BytesIO(raw), formats=RESULT_IMAGE_FORMATS)
    except (OSError, ValueError, Image.DecompressionBombError):
        raise StudioPhotoError("failed", "provider returned an unreadable image") from None
    if probe.width * probe.height > MAX_OUTPUT_PIXELS:
        raise StudioPhotoError("failed", "provider image is too large")
    try:
        return probe.convert("RGB")
    except (OSError, ValueError, Image.DecompressionBombError):
        raise StudioPhotoError("failed", "provider returned an unreadable image") from None


def get_studio_provider() -> CloudflareStudioPhotoProvider:
    settings = get_settings()
    if settings.studio_photo_provider != "cloudflare":
        raise ValueError(
            f"Unknown STUDIO_PHOTO_PROVIDER: {settings.studio_photo_provider!r}. Use 'cloudflare'."
        )
    if not settings.studio_photo_account_id or not settings.studio_photo_api_token:
        raise ValueError("STUDIO_PHOTO_ACCOUNT_ID and STUDIO_PHOTO_API_TOKEN are required")
    return CloudflareStudioPhotoProvider(
        account_id=settings.studio_photo_account_id,
        api_token=settings.studio_photo_api_token,
    )
