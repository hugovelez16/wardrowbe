import asyncio
import base64
import email.policy
import importlib.machinery
import importlib.util
import logging
import secrets
from email.parser import BytesParser
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio
from arq import create_pool
from httpx import AsyncClient
from PIL import Image
from redis.asyncio import Redis
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings, get_settings
from app.models.item import ClothingItem, ItemStatus, ProcessingKind
from app.models.user import User
from app.services import studio_photo as studio_photo_service
from app.services.background_removal import RembgProvider
from app.services.image_service import ImageService
from app.services.studio_photo import (
    PROMPT,
    CloudflareStudioPhotoProvider,
    StudioPhotoError,
    get_studio_provider,
    is_available,
    prepare_input,
)
from app.workers.image_worker import ImageWorkerSettings
from app.workers.queues import IMAGE_PROCESSING_KINDS, IMAGE_QUEUE, queue_for_kind
from app.workers.settings import get_redis_settings
from app.workers.studio_photo import studio_photo_error_key, studio_photo_item_job

JOB_ID = "studio-job-id"
GREEN = (30, 160, 40)
RED = (250, 10, 10)
BLUE = (10, 40, 230)
SUBJECT = (200, 30, 30)
WHITE = (255, 255, 255)
FLUX_PATH = "/ai/run/@cf/black-forest-labs/flux-2-klein-9b"
CF_BASE = "https://api.cloudflare.com/client/v4/accounts"
ERROR_TTL_SECONDS = 86400


# ---------------------------------------------------------------- helpers


def _color_close(actual, expected, tol: int = 8) -> bool:
    return all(abs(a - e) <= tol for a, e in zip(actual[:3], expected, strict=True))


def _jpeg_bytes(color, size=(400, 600)) -> bytes:
    buf = BytesIO()
    Image.new("RGB", size, color).save(buf, format="JPEG")
    return buf.getvalue()


def _cutout(size, box, color=SUBJECT) -> Image.Image:
    """An RGBA image that is transparent except for one opaque rectangle."""
    image = Image.new("RGBA", size, (0, 0, 0, 0))
    image.paste((*color, 255), box)
    return image


def _b64_png(image: Image.Image) -> str:
    buf = BytesIO()
    image.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode()


def _ok_response(image: Image.Image) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "success": True,
            "errors": [],
            "messages": [],
            "result": {"image": _b64_png(image)},
        },
    )


def _cf_error(status: int, *codes: int) -> httpx.Response:
    return httpx.Response(
        status,
        json={
            "success": False,
            "result": None,
            "errors": [{"code": code, "message": "error"} for code in codes],
            "messages": [],
        },
    )


def _multipart_fields(request: httpx.Request) -> dict[str, bytes]:
    raw = (
        b"Content-Type: " + request.headers["content-type"].encode() + b"\r\n\r\n" + request.content
    )
    message = BytesParser(policy=email.policy.default).parsebytes(raw)
    return {
        part.get_param("name", header="content-disposition"): part.get_payload(decode=True)
        for part in message.iter_parts()
    }


def _generate_input(mock: MagicMock) -> Image.Image:
    call = mock.call_args
    image = call.args[0] if call.args else call.kwargs["image"]
    return image


def _configure(
    monkeypatch,
    *,
    provider: str = "cloudflare",
    account: str | None = "generated",
    token: str | None = "generated",
    rembg: bool = True,
) -> SimpleNamespace:
    """Set studio settings. The string "generated" becomes a fresh random value."""
    settings = get_settings()
    account_id = secrets.token_hex(8) if account == "generated" else account
    api_token = secrets.token_hex(24) if token == "generated" else token
    monkeypatch.setattr(settings, "studio_photo_provider", provider)
    monkeypatch.setattr(settings, "studio_photo_account_id", account_id)
    monkeypatch.setattr(settings, "studio_photo_api_token", api_token)

    real_find_spec = importlib.util.find_spec

    def fake_find_spec(name, *args, **kwargs):
        if name == "rembg":
            return importlib.machinery.ModuleSpec("rembg", None) if rembg else None
        return real_find_spec(name, *args, **kwargs)

    monkeypatch.setattr(importlib.util, "find_spec", fake_find_spec)
    return SimpleNamespace(account_id=account_id, token=api_token)


async def _store(user_id, color=GREEN, size=(400, 600)) -> dict[str, str | None]:
    return await ImageService().process_and_store(
        user_id=user_id, image_data=_jpeg_bytes(color, size), original_filename="test.jpg"
    )


def _center_of(relative_path: str):
    path = ImageService().get_image_path(relative_path)
    image = Image.open(path).convert("RGB")
    return image.getpixel((image.width // 2, image.height // 2))


# ---------------------------------------------------------------- fixtures


@pytest.fixture(autouse=True)
def _no_real_http(monkeypatch):
    """Any real HTTP call from this module fails the test instead of reaching a provider."""

    def refuse(self, request):
        raise AssertionError(f"real HTTP call attempted in test: {request.url.host}")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", refuse)


@pytest.fixture(autouse=True)
def _rembg_identity(monkeypatch):
    """Simulated rembg. A 1024x1024 image (the generated shot) gets an empty mask, so no colour
    correction applies; any other image is all subject. Tests override it when they need more."""

    def fake_remove(self, image):
        if image.size == (1024, 1024):
            return Image.new("RGBA", image.size, (0, 0, 0, 0))
        return image.convert("RGBA")

    monkeypatch.setattr(RembgProvider, "remove", fake_remove)


@pytest.fixture
def studio_on(monkeypatch) -> SimpleNamespace:
    return _configure(monkeypatch)


@pytest.fixture
def studio_off(monkeypatch) -> None:
    _configure(monkeypatch, provider="")


@pytest_asyncio.fixture
async def queue_mock():
    """Yields the enqueue_job mock; the endpoint talks to a real arq pool on the test Redis."""
    pool = await create_pool(get_redis_settings())
    enqueue = AsyncMock(side_effect=lambda *args, **kwargs: MagicMock(job_id=kwargs["_job_id"]))
    with (
        patch.object(pool, "enqueue_job", enqueue),
        patch("app.api.items.create_pool", AsyncMock(return_value=pool)),
    ):
        yield enqueue
    await pool.aclose()


@pytest_asyncio.fixture
async def redis_client():
    """Real Redis client for the error keys; keys seeded here are removed at teardown."""
    client = Redis.from_url(get_settings().redis_url)
    seeded: list[str] = []

    async def seed(item_id, code: str) -> None:
        key = studio_photo_error_key(item_id)
        seeded.append(key)
        await client.set(key, code, ex=ERROR_TTL_SECONDS)

    handle = SimpleNamespace(seed=seed, get=client.get)
    yield handle
    if seeded:
        await client.delete(*seeded)
    await client.aclose()


@pytest.fixture
def cf_credentials() -> SimpleNamespace:
    return SimpleNamespace(account_id=secrets.token_hex(8), token=secrets.token_hex(24))


# ---------------------------------------------------------------- config and availability


class TestSettings:
    def test_studio_photo_is_disabled_by_default(self):
        assert Settings.model_fields["studio_photo_provider"].default == ""
        assert Settings.model_fields["studio_photo_account_id"].default is None
        assert Settings.model_fields["studio_photo_api_token"].default is None


class TestIsAvailable:
    def test_available_when_provider_credentials_and_rembg_are_present(self, monkeypatch):
        _configure(monkeypatch)
        assert is_available() is True

    @pytest.mark.parametrize(
        "overrides",
        [
            {"provider": ""},
            {"provider": "http"},
            {"account": None},
            {"account": ""},
            {"token": None},
            {"token": ""},
            {"rembg": False},
        ],
        ids=[
            "provider unset",
            "other provider",
            "account missing",
            "account empty",
            "token missing",
            "token empty",
            "rembg not installed",
        ],
    )
    def test_unavailable_when_any_requirement_is_missing(self, monkeypatch, overrides):
        _configure(monkeypatch, **overrides)
        assert is_available() is False


# ---------------------------------------------------------------- prepare_input


class TestPrepareInput:
    def test_output_is_square_rgb_no_larger_than_511(self):
        cutout = _cutout((800, 600), (100, 200, 300, 400))
        with patch.object(RembgProvider, "remove", return_value=cutout):
            out = prepare_input(Image.new("RGB", (800, 600), (5, 5, 5)))

        assert out.mode == "RGB"
        assert out.width == out.height
        assert max(out.size) <= 511

    def test_subject_is_centred_on_white(self):
        cutout = _cutout((800, 600), (100, 200, 300, 400))
        with patch.object(RembgProvider, "remove", return_value=cutout):
            out = prepare_input(Image.new("RGB", (800, 600), (5, 5, 5)))

        assert _color_close(out.getpixel((0, 0)), WHITE)
        assert _color_close(out.getpixel((out.width - 1, 0)), WHITE)
        assert _color_close(out.getpixel((0, out.height - 1)), WHITE)
        assert _color_close(out.getpixel((out.width - 1, out.height - 1)), WHITE)
        assert _color_close(out.getpixel((out.width // 2, out.height // 2)), SUBJECT)

    def test_wide_subject_is_padded_above_and_below(self):
        cutout = _cutout((800, 600), (50, 300, 750, 400))
        with patch.object(RembgProvider, "remove", return_value=cutout):
            out = prepare_input(Image.new("RGB", (800, 600), (5, 5, 5)))

        assert out.width == out.height
        assert _color_close(out.getpixel((out.width // 2, 2)), WHITE)
        assert _color_close(out.getpixel((out.width // 2, out.height - 3)), WHITE)
        assert _color_close(out.getpixel((out.width // 2, out.height // 2)), SUBJECT)

    def test_large_subject_is_downscaled_to_the_limit(self):
        cutout = _cutout((2000, 1500), (0, 0, 2000, 1500))
        with patch.object(RembgProvider, "remove", return_value=cutout):
            out = prepare_input(Image.new("RGB", (2000, 1500), (5, 5, 5)))

        assert out.width == out.height
        assert max(out.size) <= 511

    def test_hands_the_photo_to_rembg(self):
        cutout = _cutout((400, 400), (50, 50, 350, 350))
        source = Image.new("RGB", (400, 400), (5, 5, 5))
        with patch.object(RembgProvider, "remove", return_value=cutout) as remove:
            prepare_input(source)

        remove.assert_called_once()
        assert remove.call_args.args[0].size == source.size

    def test_uses_the_configured_rembg_model(self, monkeypatch):
        monkeypatch.setattr(get_settings(), "bg_removal_model", "isnet-general-use")
        seen: list[dict] = []
        real_init = RembgProvider.__init__

        def spy_init(self, *args, **kwargs):
            seen.append({**kwargs, **({"model": args[0]} if args else {})})
            real_init(self, *args, **kwargs)

        cutout = _cutout((400, 400), (50, 50, 350, 350))
        with (
            patch.object(RembgProvider, "__init__", spy_init),
            patch.object(RembgProvider, "remove", return_value=cutout),
        ):
            prepare_input(Image.new("RGB", (400, 400), (5, 5, 5)))

        assert seen and seen[0]["model"] == "isnet-general-use"


# ---------------------------------------------------------------- Cloudflare provider


class TestCloudflareGenerate:
    def test_posts_to_the_flux_model_with_bearer_auth(self, cf_credentials):
        seen: list[httpx.Request] = []

        def handler(request):
            seen.append(request)
            return _ok_response(Image.new("RGB", (1024, 1024), RED))

        provider = CloudflareStudioPhotoProvider(
            account_id=cf_credentials.account_id,
            api_token=cf_credentials.token,
            transport=httpx.MockTransport(handler),
        )
        provider.generate(Image.new("RGB", (300, 300), GREEN))

        assert len(seen) == 1
        request = seen[0]
        assert request.method == "POST"
        assert str(request.url) == f"{CF_BASE}/{cf_credentials.account_id}{FLUX_PATH}"
        assert request.headers["authorization"] == f"Bearer {cf_credentials.token}"
        assert cf_credentials.token not in str(request.url)
        assert cf_credentials.token.encode() not in request.content

    def test_sends_prompt_square_1024_and_the_input_image(self, cf_credentials):
        seen: list[httpx.Request] = []

        def handler(request):
            seen.append(request)
            return _ok_response(Image.new("RGB", (1024, 1024), RED))

        provider = CloudflareStudioPhotoProvider(
            account_id=cf_credentials.account_id,
            api_token=cf_credentials.token,
            transport=httpx.MockTransport(handler),
        )
        source = Image.new("RGB", (300, 300), GREEN)
        provider.generate(source)

        assert seen[0].headers["content-type"].startswith("multipart/form-data")
        fields = _multipart_fields(seen[0])
        assert fields["prompt"].decode() == PROMPT
        assert fields["width"] == b"1024"
        assert fields["height"] == b"1024"
        assert Image.open(BytesIO(fields["input_image_0"])).size == source.size

    def test_returns_the_decoded_result_as_rgb(self, cf_credentials):
        generated = Image.new("RGBA", (1024, 1024), (*RED, 255))

        provider = CloudflareStudioPhotoProvider(
            account_id=cf_credentials.account_id,
            api_token=cf_credentials.token,
            transport=httpx.MockTransport(lambda request: _ok_response(generated)),
        )
        result = provider.generate(Image.new("RGB", (300, 300), GREEN))

        assert result.mode == "RGB"
        assert result.size == (1024, 1024)
        assert result.getpixel((512, 512)) == RED

    @pytest.mark.parametrize(
        "response, code",
        [
            (httpx.Response(429), "quota"),
            (_cf_error(429, 1000), "quota"),
            (_cf_error(400, 3036), "quota"),
            (_cf_error(403, 4006), "quota"),
            (_cf_error(400, 3030), "blocked"),
            (_cf_error(500, 1000), "failed"),
            (httpx.Response(502, text="Bad Gateway"), "failed"),
            (httpx.Response(200, json={"success": False, "errors": [], "result": None}), "failed"),
        ],
        ids=[
            "429 without body",
            "429 with unrelated code",
            "3036 quota",
            "4006 quota",
            "3030 blocked",
            "unknown code on 500",
            "502 plain text",
            "200 with success false",
        ],
    )
    def test_maps_provider_responses_to_error_codes(self, cf_credentials, response, code):
        provider = CloudflareStudioPhotoProvider(
            account_id=cf_credentials.account_id,
            api_token=cf_credentials.token,
            transport=httpx.MockTransport(lambda request: response),
        )

        with pytest.raises(StudioPhotoError) as excinfo:
            provider.generate(Image.new("RGB", (300, 300), GREEN))

        assert excinfo.value.code == code

    @pytest.mark.parametrize(
        "exc",
        [
            httpx.ConnectError("connection refused"),
            httpx.ConnectTimeout("connect timed out"),
            httpx.ReadTimeout("read timed out"),
        ],
        ids=["connect error", "connect timeout", "read timeout"],
    )
    def test_transport_failures_and_timeouts_are_network_errors(self, cf_credentials, exc):
        def handler(request):
            raise exc

        provider = CloudflareStudioPhotoProvider(
            account_id=cf_credentials.account_id,
            api_token=cf_credentials.token,
            transport=httpx.MockTransport(handler),
        )

        with pytest.raises(StudioPhotoError) as excinfo:
            provider.generate(Image.new("RGB", (300, 300), GREEN))

        assert excinfo.value.code == "network"

    def test_token_never_reaches_the_exception_or_the_logs(self, cf_credentials, caplog):
        token = cf_credentials.token

        def handler(request):
            raise httpx.ConnectError(f"connection failed with bearer {token}")

        provider = CloudflareStudioPhotoProvider(
            account_id=cf_credentials.account_id,
            api_token=token,
            transport=httpx.MockTransport(handler),
        )
        caplog.set_level(logging.DEBUG)

        with pytest.raises(StudioPhotoError) as excinfo:
            provider.generate(Image.new("RGB", (300, 300), GREEN))

        assert token not in str(excinfo.value)
        assert token not in " ".join(str(arg) for arg in excinfo.value.args)
        assert token not in caplog.text

    def test_token_absent_from_logs_on_provider_error(self, cf_credentials, caplog):
        token = cf_credentials.token
        provider = CloudflareStudioPhotoProvider(
            account_id=cf_credentials.account_id,
            api_token=token,
            transport=httpx.MockTransport(lambda request: _cf_error(403, 9999)),
        )
        caplog.set_level(logging.DEBUG)

        with pytest.raises(StudioPhotoError) as excinfo:
            provider.generate(Image.new("RGB", (300, 300), GREEN))

        assert excinfo.value.code == "failed"
        assert token not in str(excinfo.value)
        assert token not in caplog.text


class TestGetStudioProvider:
    def test_returns_the_cloudflare_provider_with_configured_credentials(self, monkeypatch):
        creds = _configure(monkeypatch)
        provider = get_studio_provider()

        assert isinstance(provider, CloudflareStudioPhotoProvider)
        assert provider.account_id == creds.account_id
        assert provider.api_token == creds.token


# ---------------------------------------------------------------- ImageService.studio_photo


class TestImageServiceStudioPhoto:
    async def test_replaces_the_photo_and_keeps_the_original_as_backup(self, studio_on):
        stored = await _store(uuid4(), GREEN)
        generated = Image.new("RGB", (1024, 1024), RED)

        with patch.object(CloudflareStudioPhotoProvider, "generate", return_value=generated):
            result = ImageService().studio_photo(stored["image_path"])

        assert set(result) >= {
            "image_path",
            "medium_path",
            "thumbnail_path",
            "original_image_path",
        }
        assert result["image_path"] != stored["image_path"]
        assert result["original_image_path"] == stored["image_path"]
        assert _color_close(_center_of(result["image_path"]), RED)
        assert _color_close(_center_of(result["medium_path"]), RED)
        assert _color_close(_center_of(result["thumbnail_path"]), RED)
        assert _color_close(_center_of(stored["image_path"]), GREEN)

    async def test_generation_starts_from_the_original_photo(self, studio_on):
        stored = await _store(uuid4(), GREEN)

        with patch.object(
            CloudflareStudioPhotoProvider,
            "generate",
            return_value=Image.new("RGB", (1024, 1024), RED),
        ) as generate:
            ImageService().studio_photo(stored["image_path"])

        assert _color_close(_generate_input(generate).getpixel((256, 256)), GREEN)

    async def test_an_explicit_backup_is_the_generation_source(self, studio_on):
        current = await _store(uuid4(), GREEN)
        backup = await _store(uuid4(), BLUE)

        with patch.object(
            CloudflareStudioPhotoProvider,
            "generate",
            return_value=Image.new("RGB", (1024, 1024), RED),
        ) as generate:
            result = ImageService().studio_photo(
                current["image_path"], backup_path=backup["image_path"]
            )

        assert _color_close(_generate_input(generate).getpixel((256, 256)), BLUE)
        assert result["original_image_path"] == backup["image_path"]

    async def test_repeated_generations_keep_the_first_backup(self, studio_on):
        original = await _store(uuid4(), GREEN)
        svc = ImageService()

        with patch.object(
            CloudflareStudioPhotoProvider,
            "generate",
            return_value=Image.new("RGB", (1024, 1024), RED),
        ) as generate:
            first = svc.studio_photo(original["image_path"])
            second = svc.studio_photo(first["image_path"], backup_path=first["original_image_path"])

        assert first["original_image_path"] == original["image_path"]
        assert second["original_image_path"] == original["image_path"]
        assert _color_close(_generate_input(generate).getpixel((256, 256)), GREEN)
        assert _color_close(_center_of(original["image_path"]), GREEN)

    async def test_restore_returns_the_raw_photo_after_generations(self, studio_on):
        original = await _store(uuid4(), GREEN)
        svc = ImageService()

        with patch.object(
            CloudflareStudioPhotoProvider,
            "generate",
            return_value=Image.new("RGB", (1024, 1024), RED),
        ):
            first = svc.studio_photo(original["image_path"])
            second = svc.studio_photo(first["image_path"], backup_path=first["original_image_path"])

        restored = svc.restore_original(second["original_image_path"])

        assert _color_close(_center_of(restored["image_path"]), GREEN)


# ---------------------------------------------------------------- colour correction

OLIVE = (85, 95, 40)  # dark garment in the original photo
OLIVE_LIGHT = (150, 165, 95)  # same hue, lighter, as the generator returns it
PRINT_COLOR = (240, 240, 232)  # light print inside the garment
ORIGIN_SIZE = (400, 600)
SHOT_SIZE = (1024, 1024)
ORIGIN_GARMENT = (120, 150, 280, 450)
SHOT_GARMENT = (256, 256, 768, 896)
SHOT_GARMENT_SAMPLE = (300, 600, 700, 800)  # garment area below the print
SHOT_PRINT = (400, 420, 624, 520)
SHOT_BACKGROUND = (0, 0, 1024, 200)


def _median_rgb(image: Image.Image, box: tuple[int, int, int, int]) -> tuple[int, ...]:
    """Per-channel median of a region, read from its histograms."""
    region = image.convert("RGB").crop(box)
    medians = []
    for band in region.split():
        histogram = band.histogram()
        half = sum(histogram) / 2
        seen = 0
        for value, count in enumerate(histogram):
            seen += count
            if seen >= half:
                medians.append(value)
                break
    return tuple(medians)


def _stored_median(relative_path: str, box: tuple[int, int, int, int]) -> tuple[int, ...]:
    return _median_rgb(Image.open(ImageService().get_image_path(relative_path)), box)


def _origin_photo(background) -> Image.Image:
    image = Image.new("RGB", ORIGIN_SIZE, background)
    image.paste(OLIVE, ORIGIN_GARMENT)
    return image


def _shot(*, with_print: bool = False) -> Image.Image:
    """The generator output: a light garment on white, optionally with a light print."""
    image = Image.new("RGB", SHOT_SIZE, WHITE)
    image.paste(OLIVE_LIGHT, SHOT_GARMENT)
    if with_print:
        image.paste(PRINT_COLOR, SHOT_PRINT)
    return image


def _patch_rembg(monkeypatch, generated_mask) -> None:
    """Simulated rembg that tells the inputs apart by size: the 400x600 origin gets the garment
    box, the 1024x1024 generated shot gets generated_mask (an RGBA image, or an exception)."""

    def fake_remove(self, image):
        if image.size == ORIGIN_SIZE:
            # Like real rembg: the photo keeps its colours, only the alpha marks the garment.
            mask = _cutout(ORIGIN_SIZE, ORIGIN_GARMENT).getchannel("A")
            cutout = image.convert("RGBA")
            cutout.putalpha(mask)
            return cutout
        if image.size == SHOT_SIZE:
            if isinstance(generated_mask, Exception):
                raise generated_mask
            return generated_mask.copy()
        raise AssertionError(f"unexpected rembg input size: {image.size}")

    monkeypatch.setattr(RembgProvider, "remove", fake_remove)


async def _studio(monkeypatch, origin: Image.Image, shot: Image.Image, generated_mask=None):
    """Store the origin photo and run studio_photo on a fake generation. Returns (stored, result)."""
    if generated_mask is None:
        generated_mask = _cutout(SHOT_SIZE, SHOT_GARMENT)
    _patch_rembg(monkeypatch, generated_mask)

    buf = BytesIO()
    origin.save(buf, format="JPEG")
    stored = await ImageService().process_and_store(
        user_id=uuid4(), image_data=buf.getvalue(), original_filename="test.jpg"
    )
    with patch.object(CloudflareStudioPhotoProvider, "generate", return_value=shot):
        result = ImageService().studio_photo(stored["image_path"])
    return stored, result


class TestStudioPhotoColourCorrection:
    async def test_garment_colour_matches_the_original_after_generation(
        self, monkeypatch, studio_on
    ):
        stored, result = await _studio(monkeypatch, _origin_photo(BLUE), _shot())

        original = _stored_median(stored["image_path"], ORIGIN_GARMENT)
        uncorrected = _median_rgb(_shot(), SHOT_GARMENT_SAMPLE)
        assert sum(uncorrected) - sum(original) > 100  # the generator really lightened it
        assert _color_close(_stored_median(result["image_path"], SHOT_GARMENT_SAMPLE), original)

    async def test_background_stays_white_and_print_stays_visible(self, monkeypatch, studio_on):
        _, result = await _studio(monkeypatch, _origin_photo(BLUE), _shot(with_print=True))

        assert _color_close(_stored_median(result["image_path"], SHOT_BACKGROUND), WHITE)
        garment = _stored_median(result["image_path"], SHOT_GARMENT_SAMPLE)
        print_area = _stored_median(result["image_path"], SHOT_PRINT)
        assert sum(print_area) - sum(garment) > 60

    @pytest.mark.parametrize("failure", ["raises", "empty"])
    async def test_generation_is_kept_uncorrected_when_the_mask_fails(
        self, monkeypatch, studio_on, failure
    ):
        if failure == "raises":
            mask = RuntimeError("rembg failed")
        else:
            mask = Image.new("RGBA", SHOT_SIZE, (0, 0, 0, 0))

        stored, result = await _studio(monkeypatch, _origin_photo(BLUE), _shot(), mask)

        assert result["image_path"] != stored["image_path"]
        assert _color_close(_stored_median(result["image_path"], SHOT_GARMENT_SAMPLE), OLIVE_LIGHT)

    async def test_origin_background_does_not_change_the_measured_colour(
        self, monkeypatch, studio_on
    ):
        # The red background is far from the garment and lies outside the mask.
        _, result = await _studio(monkeypatch, _origin_photo(RED), _shot())

        assert _color_close(_stored_median(result["image_path"], SHOT_GARMENT_SAMPLE), OLIVE)


# ---------------------------------------------------------------- queue, kind, error key


class TestProcessingKindAndRouting:
    def test_studio_photo_is_a_processing_kind(self):
        assert ProcessingKind.studio_photo == "studio_photo"

    def test_studio_photo_runs_on_the_image_queue(self):
        assert ProcessingKind.studio_photo in IMAGE_PROCESSING_KINDS
        assert queue_for_kind("studio_photo") == IMAGE_QUEUE

    def test_image_worker_registers_the_studio_job(self):
        assert studio_photo_item_job in ImageWorkerSettings.functions


class TestStudioPhotoErrorKey:
    def test_key_format_is_per_item(self):
        item_id = uuid4()
        assert studio_photo_error_key(item_id) == f"studio_photo:error:{item_id}"
        assert studio_photo_error_key(str(item_id)) == f"studio_photo:error:{item_id}"


# ---------------------------------------------------------------- worker job


CTX_BASE = {"job_id": JOB_ID}


async def _make_item(db_session: AsyncSession, user: User, **overrides) -> ClothingItem:
    paths = await _store(user.id, GREEN)
    defaults = {
        "user_id": user.id,
        "type": "shirt",
        "image_path": paths["image_path"],
        "medium_path": paths["medium_path"],
        "thumbnail_path": paths["thumbnail_path"],
        "image_hash": paths["image_hash"],
        "status": ItemStatus.processing,
        "processing_kind": ProcessingKind.studio_photo,
        "ai_job_id": JOB_ID,
    }
    defaults.update(overrides)
    item = ClothingItem(**defaults)
    db_session.add(item)
    await db_session.commit()
    await db_session.refresh(item)
    return item


async def _reload(db_session: AsyncSession, item_id) -> ClothingItem:
    db_session.expire_all()
    result = await db_session.execute(select(ClothingItem).where(ClothingItem.id == item_id))
    return result.scalar_one()


async def _run(db_session: AsyncSession, item_id, redis=None, **kwargs) -> dict:
    ctx = {**CTX_BASE, "redis": redis if redis is not None else AsyncMock()}
    with (
        patch("app.workers.studio_photo.get_db_session", return_value=db_session),
        patch.object(db_session, "close", new_callable=AsyncMock),
    ):
        return await studio_photo_item_job(ctx, str(item_id), **kwargs)


class TestStudioPhotoItemJob:
    @pytest.mark.parametrize("final_status", [ItemStatus.ready, ItemStatus.error])
    async def test_success_replaces_the_photo_and_ends_on_final_status(
        self, db_session: AsyncSession, test_user: User, studio_on, final_status
    ):
        item = await _make_item(db_session, test_user)
        old_path = item.image_path

        with patch.object(
            CloudflareStudioPhotoProvider,
            "generate",
            return_value=Image.new("RGB", (1024, 1024), RED),
        ):
            result = await _run(db_session, item.id, final_status=final_status)

        assert result["status"] == "success"
        refreshed = await _reload(db_session, item.id)
        assert refreshed.status == final_status
        assert refreshed.processing_kind is None
        assert refreshed.ai_job_id is None
        assert refreshed.original_image_path == old_path
        assert refreshed.image_path != old_path
        assert _color_close(_center_of(refreshed.image_path), RED)

    async def test_a_second_run_keeps_the_first_backup(
        self, db_session: AsyncSession, test_user: User, studio_on
    ):
        item = await _make_item(db_session, test_user)
        original_path = item.image_path

        with patch.object(
            CloudflareStudioPhotoProvider,
            "generate",
            return_value=Image.new("RGB", (1024, 1024), RED),
        ):
            await _run(db_session, item.id)
            await db_session.execute(
                update(ClothingItem)
                .where(ClothingItem.id == item.id)
                .values(
                    ai_job_id=JOB_ID,
                    processing_kind=ProcessingKind.studio_photo,
                    status=ItemStatus.processing,
                )
            )
            await db_session.commit()
            await _run(db_session, item.id)

        refreshed = await _reload(db_session, item.id)
        assert refreshed.original_image_path == original_path
        assert refreshed.status == ItemStatus.ready

    @pytest.mark.parametrize("code", ["quota", "blocked", "network", "failed"])
    @pytest.mark.parametrize("final_status", [ItemStatus.ready, ItemStatus.error])
    async def test_studio_error_keeps_the_photo_and_is_not_an_item_error(
        self, db_session: AsyncSession, test_user: User, studio_on, code, final_status
    ):
        item = await _make_item(db_session, test_user)
        old_path = item.image_path
        redis = AsyncMock()

        with patch.object(
            CloudflareStudioPhotoProvider, "generate", side_effect=StudioPhotoError(code)
        ):
            await _run(db_session, item.id, redis=redis, final_status=final_status)

        refreshed = await _reload(db_session, item.id)
        assert refreshed.status == final_status
        assert refreshed.image_path == old_path
        assert refreshed.processing_kind is None
        assert refreshed.ai_job_id is None
        redis.set.assert_awaited_once_with(
            studio_photo_error_key(item.id), code, ex=ERROR_TTL_SECONDS
        )

    async def test_unexpected_exception_restores_the_item_and_records_failed(
        self, db_session: AsyncSession, test_user: User, studio_on
    ):
        item = await _make_item(db_session, test_user)
        old_path = item.image_path
        redis = AsyncMock()

        with patch.object(
            CloudflareStudioPhotoProvider, "generate", side_effect=RuntimeError("boom")
        ):
            result = await _run(db_session, item.id, redis=redis)

        assert result["status"] == "error"
        refreshed = await _reload(db_session, item.id)
        assert refreshed.status == ItemStatus.ready
        assert refreshed.image_path == old_path
        assert refreshed.processing_kind is None
        assert refreshed.ai_job_id is None
        redis.set.assert_awaited_once_with(
            studio_photo_error_key(item.id), "failed", ex=ERROR_TTL_SECONDS
        )

    async def test_missing_item_returns_an_error_without_raising(
        self, db_session: AsyncSession, studio_on
    ):
        result = await _run(db_session, uuid4())

        assert result["status"] == "error"

    async def test_job_cancelled_before_it_started_does_nothing(
        self, db_session: AsyncSession, test_user: User, studio_on
    ):
        item = await _make_item(
            db_session, test_user, status=ItemStatus.ready, processing_kind=None, ai_job_id=None
        )
        old_path = item.image_path

        with patch.object(CloudflareStudioPhotoProvider, "generate") as generate:
            result = await _run(db_session, item.id)

        generate.assert_not_called()
        assert result["status"] == "cancelled"
        refreshed = await _reload(db_session, item.id)
        assert refreshed.image_path == old_path
        assert refreshed.status == ItemStatus.ready


# ---------------------------------------------------------------- endpoints


async def _post(client: AsyncClient, headers, item_id):
    return await client.post(f"/api/v1/items/{item_id}/studio-photo", headers=headers)


async def _get(client: AsyncClient, headers, item_id):
    return await client.get(f"/api/v1/items/{item_id}/studio-photo", headers=headers)


async def _other_users_item(db_session: AsyncSession) -> ClothingItem:
    other_id = uuid4()
    other = User(
        id=other_id,
        external_id=f"other-{other_id}",
        email=f"other-{other_id}@example.com",
        display_name="Other",
        timezone="UTC",
        is_active=True,
        onboarding_completed=False,
    )
    db_session.add(other)
    await db_session.commit()
    return await _make_item(
        db_session, other, status=ItemStatus.ready, processing_kind=None, ai_job_id=None
    )


class TestStudioPhotoEndpointPost:
    async def test_unauthenticated_is_rejected(self, client: AsyncClient):
        response = await client.post(f"/api/v1/items/{uuid4()}/studio-photo")

        assert response.status_code == 401

    async def test_malformed_item_id_is_rejected(
        self, client: AsyncClient, auth_headers, studio_on
    ):
        response = await _post(client, auth_headers, "not-a-uuid")

        assert response.status_code == 422

    async def test_unknown_item_is_not_found(
        self, client: AsyncClient, auth_headers, studio_on, queue_mock
    ):
        response = await _post(client, auth_headers, uuid4())

        assert response.status_code == 404
        queue_mock.assert_not_awaited()

    async def test_another_users_item_is_not_found(
        self, client: AsyncClient, auth_headers, studio_on, queue_mock, db_session: AsyncSession
    ):
        item = await _other_users_item(db_session)

        response = await _post(client, auth_headers, item.id)

        assert response.status_code == 404
        queue_mock.assert_not_awaited()
        assert (await _reload(db_session, item.id)).status == ItemStatus.ready

    @pytest.mark.parametrize(
        "overrides",
        [{"provider": ""}, {"token": None}, {"account": None}, {"rembg": False}],
        ids=["provider unset", "token missing", "account missing", "rembg not installed"],
    )
    async def test_unavailable_feature_returns_coded_400(
        self,
        client: AsyncClient,
        auth_headers,
        monkeypatch,
        queue_mock,
        test_user: User,
        db_session: AsyncSession,
        overrides,
    ):
        _configure(monkeypatch, **overrides)
        item = await _make_item(
            db_session, test_user, status=ItemStatus.ready, processing_kind=None, ai_job_id=None
        )

        response = await _post(client, auth_headers, item.id)

        assert response.status_code == 400
        assert response.json()["error_code"] == "STUDIO_PHOTO_UNAVAILABLE"
        queue_mock.assert_not_awaited()
        assert (await _reload(db_session, item.id)).processing_kind is None

    async def test_item_without_image_is_rejected(
        self,
        client: AsyncClient,
        auth_headers,
        test_user: User,
        studio_on,
        db_session: AsyncSession,
    ):
        item = ClothingItem(
            user_id=test_user.id, type="shirt", image_path="", status=ItemStatus.ready
        )
        db_session.add(item)
        await db_session.commit()
        await db_session.refresh(item)

        response = await _post(client, auth_headers, item.id)

        assert response.status_code == 400
        assert response.json()["error_code"] == "ITEM_HAS_NO_IMAGE"

    async def test_queues_the_job_and_marks_the_item_processing(
        self,
        client: AsyncClient,
        auth_headers,
        test_user: User,
        studio_on,
        queue_mock,
        db_session: AsyncSession,
    ):
        item = await _make_item(
            db_session, test_user, status=ItemStatus.ready, processing_kind=None, ai_job_id=None
        )

        response = await _post(client, auth_headers, item.id)

        assert response.status_code == 200
        job_id = response.json()["job_id"]
        queue_mock.assert_awaited_once()
        args, kwargs = queue_mock.await_args
        assert args[0] == "studio_photo_item_job"
        assert args[1] == str(item.id)
        assert kwargs["_job_id"] == job_id
        assert kwargs["_queue_name"] == IMAGE_QUEUE
        refreshed = await _reload(db_session, item.id)
        assert refreshed.status == ItemStatus.processing
        assert refreshed.processing_kind == "studio_photo"
        assert refreshed.ai_job_id == job_id

    async def test_second_request_while_running_is_refused(
        self,
        client: AsyncClient,
        auth_headers,
        test_user: User,
        studio_on,
        queue_mock,
        db_session: AsyncSession,
    ):
        item = await _make_item(
            db_session, test_user, status=ItemStatus.ready, processing_kind=None, ai_job_id=None
        )

        first = await _post(client, auth_headers, item.id)
        second = await _post(client, auth_headers, item.id)

        assert first.status_code == 200
        assert second.status_code == 409
        assert second.json()["error_code"] == "ITEM_BUSY"
        assert queue_mock.await_count == 1

    @pytest.mark.parametrize(
        "state",
        [
            {"ai_job_id": "live-studio", "processing_kind": "studio_photo"},
            {"ai_job_id": "live-removal", "processing_kind": "background_removal"},
            {"ai_job_id": "live-tagging", "processing_kind": None},
            {"ai_job_id": None, "processing_kind": None},
        ],
        ids=["live studio job", "live removal", "pending tagging", "orphaned"],
    )
    async def test_busy_items_are_refused(
        self,
        client: AsyncClient,
        auth_headers,
        test_user: User,
        studio_on,
        queue_mock,
        db_session: AsyncSession,
        state,
    ):
        item = await _make_item(db_session, test_user, status=ItemStatus.processing, **state)

        response = await _post(client, auth_headers, item.id)

        assert response.status_code == 409
        assert response.json()["error_code"] == "ITEM_BUSY"
        queue_mock.assert_not_awaited()

    async def test_clears_a_previous_error_code(
        self,
        client: AsyncClient,
        auth_headers,
        test_user: User,
        studio_on,
        queue_mock,
        db_session: AsyncSession,
        redis_client,
    ):
        item = await _make_item(
            db_session, test_user, status=ItemStatus.ready, processing_kind=None, ai_job_id=None
        )
        await redis_client.seed(item.id, "quota")

        response = await _post(client, auth_headers, item.id)

        assert response.status_code == 200
        assert await redis_client.get(studio_photo_error_key(item.id)) is None

    @pytest.mark.parametrize(
        "enqueue_behaviour",
        ["raises", "returns none"],
    )
    async def test_queue_failure_is_500_and_releases_the_claim(
        self,
        client: AsyncClient,
        auth_headers,
        test_user: User,
        studio_on,
        queue_mock,
        db_session: AsyncSession,
        enqueue_behaviour,
    ):
        if enqueue_behaviour == "raises":
            queue_mock.side_effect = ConnectionError("redis down")
        else:
            queue_mock.side_effect = lambda *args, **kwargs: None
        item = await _make_item(
            db_session, test_user, status=ItemStatus.ready, processing_kind=None, ai_job_id=None
        )

        response = await _post(client, auth_headers, item.id)

        assert response.status_code == 500
        assert response.json()["error_code"] == "JOB_QUEUE_UNAVAILABLE"
        refreshed = await _reload(db_session, item.id)
        assert refreshed.processing_kind is None
        assert refreshed.ai_job_id is None
        assert refreshed.status == ItemStatus.ready


class TestStudioPhotoEndpointGet:
    async def test_unauthenticated_is_rejected(self, client: AsyncClient):
        response = await client.get(f"/api/v1/items/{uuid4()}/studio-photo")

        assert response.status_code == 401

    async def test_malformed_item_id_is_rejected(self, client: AsyncClient, auth_headers):
        response = await _get(client, auth_headers, "not-a-uuid")

        assert response.status_code == 422

    async def test_unknown_item_is_not_found(self, client: AsyncClient, auth_headers):
        response = await _get(client, auth_headers, uuid4())

        assert response.status_code == 404

    async def test_another_users_item_is_not_found(
        self, client: AsyncClient, auth_headers, db_session: AsyncSession, redis_client
    ):
        item = await _other_users_item(db_session)
        await redis_client.seed(item.id, "blocked")

        response = await _get(client, auth_headers, item.id)

        assert response.status_code == 404
        assert "blocked" not in response.text

    async def test_no_recorded_error_returns_null(
        self, client: AsyncClient, auth_headers, test_user: User, db_session: AsyncSession
    ):
        item = await _make_item(
            db_session, test_user, status=ItemStatus.ready, processing_kind=None, ai_job_id=None
        )

        response = await _get(client, auth_headers, item.id)

        assert response.status_code == 200
        assert response.json() == {"error_code": None}

    async def test_returns_the_recorded_error_code(
        self,
        client: AsyncClient,
        auth_headers,
        test_user: User,
        db_session: AsyncSession,
        redis_client,
    ):
        item = await _make_item(
            db_session, test_user, status=ItemStatus.ready, processing_kind=None, ai_job_id=None
        )
        await redis_client.seed(item.id, "quota")

        response = await _get(client, auth_headers, item.id)

        assert response.status_code == 200
        assert response.json() == {"error_code": "quota"}

    async def test_error_code_of_another_item_is_not_returned(
        self,
        client: AsyncClient,
        auth_headers,
        test_user: User,
        db_session: AsyncSession,
        redis_client,
    ):
        recorded = await _make_item(
            db_session, test_user, status=ItemStatus.ready, processing_kind=None, ai_job_id=None
        )
        clean = await _make_item(
            db_session, test_user, status=ItemStatus.ready, processing_kind=None, ai_job_id=None
        )
        await redis_client.seed(recorded.id, "failed")

        response = await _get(client, auth_headers, clean.id)

        assert response.json() == {"error_code": None}


# ---------------------------------------------------------------- user cancel


def _fresh_redis_pool(*args, **kwargs) -> Redis:
    return Redis.from_url(get_settings().redis_url)


def _abort_job_mock() -> MagicMock:
    return MagicMock(return_value=SimpleNamespace(abort=AsyncMock()))


class TestStudioPhotoUserCancel:
    async def test_cancel_clears_the_studio_error(
        self,
        client: AsyncClient,
        auth_headers,
        test_user: User,
        db_session: AsyncSession,
        redis_client,
    ):
        item = await _make_item(db_session, test_user, ai_job_id="live-studio")
        await redis_client.seed(item.id, "failed")

        with (
            patch("app.api.items.create_pool", AsyncMock(side_effect=_fresh_redis_pool)),
            patch("app.api.items.Job", _abort_job_mock()),
        ):
            response = await client.post(
                f"/api/v1/items/{item.id}/cancel-analysis", headers=auth_headers
            )

        assert response.status_code == 200
        assert response.json()["status"] == "ready"
        assert await redis_client.get(studio_photo_error_key(item.id)) is None

    async def test_bulk_cancel_clears_the_studio_error(
        self,
        client: AsyncClient,
        auth_headers,
        test_user: User,
        db_session: AsyncSession,
        redis_client,
    ):
        item = await _make_item(db_session, test_user, ai_job_id="live-studio")
        await redis_client.seed(item.id, "failed")

        with (
            patch("app.api.items.create_pool", AsyncMock(side_effect=_fresh_redis_pool)),
            patch("app.api.items.Job", _abort_job_mock()),
        ):
            response = await client.post(
                "/api/v1/items/bulk/cancel-analysis",
                headers=auth_headers,
                json={"item_ids": [str(item.id)]},
            )

        assert response.status_code == 200
        assert response.json()["cancelled"] == 1
        assert await redis_client.get(studio_photo_error_key(item.id)) is None

    async def test_worker_records_nothing_when_the_user_cancelled_first(
        self, db_session: AsyncSession, test_user: User, studio_on
    ):
        item = await _make_item(db_session, test_user)
        redis = AsyncMock()

        async def user_cancel_then_abort(fn, *args, **kwargs):
            # cancel-analysis clears the owner under the row lock, then the abort lands
            await db_session.execute(
                update(ClothingItem)
                .where(ClothingItem.id == item.id)
                .values(status=ItemStatus.ready, ai_job_id=None, processing_kind=None)
            )
            await db_session.commit()
            raise asyncio.CancelledError()

        with (
            patch("app.workers.studio_photo.asyncio.to_thread", side_effect=user_cancel_then_abort),
            pytest.raises(asyncio.CancelledError),
        ):
            await _run(db_session, item.id, redis=redis)

        redis.set.assert_not_awaited()
        assert (await _reload(db_session, item.id)).ai_job_id is None


# ---------------------------------------------------------------- health


class TestHealthFeatures:
    async def test_reports_studio_photo_enabled_when_available(
        self, client: AsyncClient, studio_on
    ):
        response = await client.get("/api/v1/health/features")

        assert response.status_code == 200
        assert response.json()["studio_photo"] is True

    async def test_reports_studio_photo_disabled_when_unconfigured(
        self, client: AsyncClient, studio_off
    ):
        response = await client.get("/api/v1/health/features")

        assert response.status_code == 200
        assert response.json()["studio_photo"] is False


# ---------------------------------------------------------------- review fixes


class TestStudioPhotoReviewFixes:
    async def test_daily_limit_is_20_requests_per_user(
        self,
        client: AsyncClient,
        auth_headers,
        test_user: User,
        studio_on,
        queue_mock,
        db_session: AsyncSession,
    ):
        item = await _make_item(
            db_session, test_user, status=ItemStatus.ready, processing_kind=None, ai_job_id=None
        )

        first = await _post(client, auth_headers, item.id)
        refused = [await _post(client, auth_headers, item.id) for _ in range(19)]
        limited = await _post(client, auth_headers, item.id)

        assert first.status_code == 200
        assert [r.status_code for r in refused] == [409] * 19
        assert limited.status_code == 429
        assert limited.json()["error_code"] == "RATE_LIMITED"
        assert queue_mock.await_count == 1

    async def test_queued_response_reports_status(
        self,
        client: AsyncClient,
        auth_headers,
        test_user: User,
        studio_on,
        queue_mock,
        db_session: AsyncSession,
    ):
        item = await _make_item(
            db_session, test_user, status=ItemStatus.ready, processing_kind=None, ai_job_id=None
        )

        response = await _post(client, auth_headers, item.id)

        assert response.json()["status"] == "queued"

    async def test_cancelled_job_restores_the_item_records_failed_and_reraises(
        self, db_session: AsyncSession, test_user: User, studio_on
    ):
        item = await _make_item(db_session, test_user)
        old_path = item.image_path
        redis = AsyncMock()

        with patch.object(
            CloudflareStudioPhotoProvider, "generate", side_effect=asyncio.CancelledError()
        ):
            with pytest.raises(asyncio.CancelledError):
                await _run(db_session, item.id, redis=redis)

        refreshed = await _reload(db_session, item.id)
        assert refreshed.status == ItemStatus.ready
        assert refreshed.image_path == old_path
        assert refreshed.processing_kind is None
        assert refreshed.ai_job_id is None
        redis.set.assert_awaited_once_with(
            studio_photo_error_key(item.id), "failed", ex=ERROR_TTL_SECONDS
        )

    async def test_manual_restore_clears_the_studio_error(
        self,
        client: AsyncClient,
        auth_headers,
        test_user: User,
        studio_on,
        db_session: AsyncSession,
        redis_client,
    ):
        backup = await _store(test_user.id, BLUE)
        item = await _make_item(
            db_session,
            test_user,
            status=ItemStatus.ready,
            processing_kind=None,
            ai_job_id=None,
            original_image_path=backup["image_path"],
        )
        await redis_client.seed(item.id, "quota")

        response = await client.post(
            f"/api/v1/items/{item.id}/restore-original", headers=auth_headers
        )

        assert response.status_code == 200
        assert await redis_client.get(studio_photo_error_key(item.id)) is None

    async def test_manual_photo_replacement_clears_the_studio_error(
        self,
        client: AsyncClient,
        auth_headers,
        test_user: User,
        studio_on,
        db_session: AsyncSession,
        redis_client,
    ):
        item = await _make_item(
            db_session, test_user, status=ItemStatus.ready, processing_kind=None, ai_job_id=None
        )
        await redis_client.seed(item.id, "blocked")

        response = await client.put(
            f"/api/v1/items/{item.id}/image",
            headers=auth_headers,
            files={"image": ("photo.jpg", _jpeg_bytes(BLUE), "image/jpeg")},
        )

        assert response.status_code == 200
        assert await redis_client.get(studio_photo_error_key(item.id)) is None

    async def test_redis_outage_does_not_fail_a_manual_photo_change(
        self,
        client: AsyncClient,
        auth_headers,
        test_user: User,
        studio_on,
        db_session: AsyncSession,
    ):
        backup = await _store(test_user.id, BLUE)
        item = await _make_item(
            db_session,
            test_user,
            status=ItemStatus.ready,
            processing_kind=None,
            ai_job_id=None,
            original_image_path=backup["image_path"],
        )

        with patch(
            "app.api.items.create_pool", AsyncMock(side_effect=ConnectionError("redis down"))
        ):
            response = await client.post(
                f"/api/v1/items/{item.id}/restore-original", headers=auth_headers
            )

        assert response.status_code == 200

    def test_total_deadline_is_a_network_error(self, cf_credentials, monkeypatch):
        monkeypatch.setattr(studio_photo_service, "REQUEST_TIMEOUT_SECONDS", 0)

        class Trickle(httpx.SyncByteStream):
            def __iter__(self):
                yield b'{"success": '
                yield b"true}"

        provider = CloudflareStudioPhotoProvider(
            account_id=cf_credentials.account_id,
            api_token=cf_credentials.token,
            transport=httpx.MockTransport(lambda request: httpx.Response(200, stream=Trickle())),
        )

        with pytest.raises(StudioPhotoError) as excinfo:
            provider.generate(Image.new("RGB", (300, 300), GREEN))

        assert excinfo.value.code == "network"

    def test_webp_result_is_accepted(self, cf_credentials):
        buf = BytesIO()
        Image.new("RGB", (64, 64), RED).save(buf, format="WEBP", lossless=True)
        response = httpx.Response(
            200,
            json={
                "success": True,
                "errors": [],
                "result": {"image": base64.b64encode(buf.getvalue()).decode()},
            },
        )
        provider = CloudflareStudioPhotoProvider(
            account_id=cf_credentials.account_id,
            api_token=cf_credentials.token,
            transport=httpx.MockTransport(lambda request: response),
        )

        result = provider.generate(Image.new("RGB", (300, 300), GREEN))

        assert result.size == (64, 64)

    def test_gif_result_is_rejected(self, cf_credentials):
        buf = BytesIO()
        Image.new("RGB", (64, 64), RED).save(buf, format="GIF")
        response = httpx.Response(
            200,
            json={
                "success": True,
                "errors": [],
                "result": {"image": base64.b64encode(buf.getvalue()).decode()},
            },
        )
        provider = CloudflareStudioPhotoProvider(
            account_id=cf_credentials.account_id,
            api_token=cf_credentials.token,
            transport=httpx.MockTransport(lambda request: response),
        )

        with pytest.raises(StudioPhotoError) as excinfo:
            provider.generate(Image.new("RGB", (300, 300), GREEN))

        assert excinfo.value.code == "failed"
