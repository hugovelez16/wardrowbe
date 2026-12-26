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
import numpy as np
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
# Alpha from which a pixel counts as garment; softer edge pixels are left out of the colour.
OPAQUE_ALPHA = 250
# The colour median is stable long before every garment pixel is read.
COLOUR_SAMPLE_PIXELS = 200_000
SHIFT_BLOCK_PIXELS = 256_000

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


def cut_subject(image: Image.Image, remover: RembgProvider) -> Image.Image:
    """Return the subject as RGBA, cropped to the bounding box of its alpha."""
    cutout = remover.remove(image).convert("RGBA")
    box = cutout.getchannel("A").getbbox()
    if box is None:
        raise StudioPhotoError("failed", "no subject found in the photo")
    return cutout.crop(box)


def compose_input(subject: Image.Image) -> Image.Image:
    """Centre the subject on a white square and fit it to the model input size."""
    margin = round(max(subject.size) * INPUT_MARGIN_RATIO)
    side = max(subject.size) + 2 * margin
    canvas = Image.new("RGBA", (side, side), (255, 255, 255, 255))
    canvas.alpha_composite(subject, ((side - subject.width) // 2, (side - subject.height) // 2))
    rgb = canvas.convert("RGB")
    if side > INPUT_MAX_SIDE:
        rgb = rgb.resize((INPUT_MAX_SIDE, INPUT_MAX_SIDE), Image.Resampling.LANCZOS)
    return rgb


def prepare_input(image: Image.Image) -> Image.Image:
    """Cut the subject out, centre it on a white square and fit it to the model input size."""
    return compose_input(cut_subject(image, RembgProvider(model=get_settings().bg_removal_model)))


_RGB_TO_XYZ = np.array(
    [
        [0.4124564, 0.3575761, 0.1804375],
        [0.2126729, 0.7151522, 0.0721750],
        [0.0193339, 0.1191920, 0.9503041],
    ],
    dtype=np.float32,
)
_XYZ_TO_RGB = np.linalg.inv(_RGB_TO_XYZ).astype(np.float32)
_D65 = np.array([0.95047, 1.0, 1.08883], dtype=np.float32)


def _srgb_to_lab(rgb: np.ndarray) -> np.ndarray:
    """Convert (N, 3) sRGB values in 0-255 to CIELAB (D65)."""
    c = rgb.astype(np.float32) / np.float32(255)
    linear = np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)
    xyz = (linear @ _RGB_TO_XYZ.T) / _D65
    f = np.where(xyz > 0.008856, np.cbrt(xyz), 7.787 * xyz + 16 / 116)
    return np.stack(
        [116 * f[:, 1] - 16, 500 * (f[:, 0] - f[:, 1]), 200 * (f[:, 1] - f[:, 2])], axis=1
    )


def _lab_to_srgb(lab: np.ndarray) -> np.ndarray:
    """Convert (N, 3) CIELAB values to sRGB in 0-255, clipped to the gamut."""
    fy = (lab[:, 0] + 16) / 116
    f = np.stack([fy + lab[:, 1] / 500, fy, fy - lab[:, 2] / 200], axis=1)
    xyz = np.where(f > 0.206893, f**3, (f - 16 / 116) / 7.787) * _D65
    linear = np.clip(xyz @ _XYZ_TO_RGB.T, 0, 1)
    srgb = np.where(linear <= 0.0031308, 12.92 * linear, 1.055 * linear ** (1 / 2.4) - 0.055)
    return np.clip(srgb * 255, 0, 255)


def _garment_lab(pixels: np.ndarray) -> np.ndarray:
    """Median CIELAB colour of (N, 3) sRGB garment pixels, sampled evenly when there are many."""
    step = max(1, len(pixels) // COLOUR_SAMPLE_PIXELS)
    return np.median(_srgb_to_lab(pixels[::step]), axis=0)


def _alpha_of(generated: Image.Image, remover: RembgProvider) -> np.ndarray | None:
    try:
        layer = remover.remove(generated)
    except Exception:
        logger.warning(
            "Studio photo colour match skipped: background removal failed", exc_info=True
        )
        return None
    if layer.size != generated.size:
        logger.warning("Studio photo colour match skipped: mask size differs from the photo")
        return None
    return np.asarray(layer.convert("RGBA").getchannel("A"))


def _shift(rgb: np.ndarray, alpha: np.ndarray, delta: np.ndarray) -> np.ndarray:
    """Add the same LAB offset to every pixel with alpha > 0, weighted by its alpha.

    Pixels are converted in fixed-size blocks so the float buffers stay small on large photos.
    """
    out = rgb.copy()
    flat_out = out.reshape(-1, 3)
    flat_rgb = rgb.reshape(-1, 3)
    flat_alpha = alpha.reshape(-1)
    touched = np.flatnonzero(flat_alpha > 0)
    for start in range(0, touched.size, SHIFT_BLOCK_PIXELS):
        index = touched[start : start + SHIFT_BLOCK_PIXELS]
        block = flat_rgb[index]
        lab = _srgb_to_lab(block)
        lab += delta
        lab[:, 0] = np.clip(lab[:, 0], 0, 100)
        shifted = _lab_to_srgb(lab)
        weight = (flat_alpha[index].astype(np.float32) / 255)[:, None]
        blended = block * (1 - weight) + shifted * weight
        flat_out[index] = np.clip(np.rint(blended), 0, 255).astype(np.uint8)
    return out


def match_color(
    generated: Image.Image, subject: Image.Image, remover: RembgProvider
) -> Image.Image:
    """Shift the generated garment so its median colour matches the original garment.

    The shift is one constant offset, so prints and shadows keep their contrast. When the
    mask or the colours are unusable, the generated image is returned unchanged.
    """
    alpha = _alpha_of(generated, remover)
    if alpha is None:
        return generated

    garment = np.asarray(subject.convert("RGBA"))
    source = garment[garment[..., 3] >= OPAQUE_ALPHA][:, :3]
    rgb = np.asarray(generated.convert("RGB"))
    opaque = alpha >= OPAQUE_ALPHA
    if source.size == 0 or not opaque.any():
        logger.warning("Studio photo colour match skipped: no opaque garment pixels")
        return generated

    delta = _garment_lab(source) - _garment_lab(rgb[opaque])
    return Image.fromarray(_shift(rgb, alpha, delta))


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
