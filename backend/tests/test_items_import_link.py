from io import BytesIO
from unittest.mock import AsyncMock, patch
from uuid import UUID

import pytest
from httpx import AsyncClient
from PIL import Image
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models.item import ClothingItem
from app.models.user import User
from app.services import link_import_service
from app.services.link_import_service import FetchResult, LinkImportError, ProductPreview

PREVIEW_URL = "/api/v1/items/import-link/preview"
IMPORT_URL = "/api/v1/items/import-link"
PRODUCT_URL = "https://shop.example.test/products/linen-shirt"
IMAGE_URL = "https://cdn.example.test/linen-shirt.jpg"

ERROR_STATUS = [
    ("LINK_URL_INVALID", 400),
    ("LINK_URL_BLOCKED", 400),
    ("LINK_FETCH_FAILED", 502),
    ("LINK_TOO_LARGE", 413),
    ("LINK_CONTENT_TYPE", 422),
    ("LINK_NO_DATA", 422),
]


def _jpeg_bytes(color: tuple[int, int, int] = (100, 150, 200)) -> bytes:
    buf = BytesIO()
    Image.new("RGB", (50, 50), color).save(buf, format="JPEG")
    return buf.getvalue()


class FakePreview:
    def __init__(self, result: ProductPreview | None = None, error: Exception | None = None):
        self.result = result or ProductPreview(name="Linen Shirt", brand="Acme", images=[IMAGE_URL])
        self.error = error
        self.calls: list[str] = []

    async def __call__(self, url: str, **kwargs) -> ProductPreview:
        self.calls.append(url)
        if self.error is not None:
            raise self.error
        return self.result


class FakeFetch:
    def __init__(self, result: FetchResult | None = None, error: Exception | None = None):
        self.result = result
        self.error = error
        self.calls: list[dict] = []

    async def __call__(self, url: str, **kwargs) -> FetchResult:
        self.calls.append({"url": url, **kwargs})
        if self.error is not None:
            raise self.error
        return self.result


@pytest.fixture
def fake_preview(monkeypatch: pytest.MonkeyPatch) -> FakePreview:
    fake = FakePreview()
    monkeypatch.setattr(link_import_service, "preview", fake)
    return fake


@pytest.fixture
def fake_fetch(monkeypatch: pytest.MonkeyPatch) -> FakeFetch:
    fake = FakeFetch(
        result=FetchResult(url=IMAGE_URL, content_type="image/jpeg", body=_jpeg_bytes())
    )
    monkeypatch.setattr(link_import_service, "fetch", fake)
    return fake


@pytest.fixture
def no_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fail(host: str, port: int) -> list[str]:
        raise AssertionError(f"DNS lookup attempted for {host}")

    monkeypatch.setattr(link_import_service, "_resolve", fail)


class TestImportLinkPreview:
    @pytest.mark.asyncio
    async def test_returns_name_brand_and_candidate_images(
        self, client: AsyncClient, auth_headers, fake_preview
    ):
        response = await client.post(PREVIEW_URL, json={"url": PRODUCT_URL}, headers=auth_headers)

        assert response.status_code == 200, response.text
        assert response.json() == {
            "source_url": PRODUCT_URL,
            "name": "Linen Shirt",
            "brand": "Acme",
            "images": [IMAGE_URL],
        }
        assert fake_preview.calls == [PRODUCT_URL]

    @pytest.mark.asyncio
    async def test_name_and_brand_may_be_null(self, client: AsyncClient, auth_headers, monkeypatch):
        fake = FakePreview(ProductPreview(name=None, brand=None, images=[IMAGE_URL]))
        monkeypatch.setattr(link_import_service, "preview", fake)

        response = await client.post(PREVIEW_URL, json={"url": PRODUCT_URL}, headers=auth_headers)

        assert response.status_code == 200
        assert response.json()["name"] is None
        assert response.json()["brand"] is None
        assert response.json()["images"] == [IMAGE_URL]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("code", "status"), ERROR_STATUS)
    async def test_service_errors_map_to_status_and_code(
        self, client: AsyncClient, auth_headers, monkeypatch, code, status
    ):
        fake = FakePreview(error=LinkImportError("boom", code=code))
        monkeypatch.setattr(link_import_service, "preview", fake)

        response = await client.post(PREVIEW_URL, json={"url": PRODUCT_URL}, headers=auth_headers)

        assert response.status_code == status
        assert response.json()["error_code"] == code

    @pytest.mark.asyncio
    async def test_upstream_timeout_is_a_bad_gateway(
        self, client: AsyncClient, auth_headers, monkeypatch
    ):
        fake = FakePreview(error=LinkImportError("timed out", code="LINK_FETCH_FAILED"))
        monkeypatch.setattr(link_import_service, "preview", fake)

        response = await client.post(PREVIEW_URL, json={"url": PRODUCT_URL}, headers=auth_headers)

        assert response.status_code == 502
        assert response.json()["error_code"] == "LINK_FETCH_FAILED"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("body", [{}, {"url": None}], ids=["missing", "null"])
    async def test_missing_or_null_url_is_422(
        self, client: AsyncClient, auth_headers, fake_preview, body
    ):
        response = await client.post(PREVIEW_URL, json=body, headers=auth_headers)

        assert response.status_code == 422
        assert fake_preview.calls == []

    @pytest.mark.asyncio
    async def test_without_auth_it_is_rejected_like_other_item_endpoints(
        self, client: AsyncClient, fake_preview
    ):
        baseline = await client.get("/api/v1/items")
        response = await client.post(PREVIEW_URL, json={"url": PRODUCT_URL})

        assert response.status_code == baseline.status_code
        assert response.status_code in (401, 403)
        assert fake_preview.calls == []

    @pytest.mark.asyncio
    async def test_rate_limit_is_twenty_per_minute_per_user(
        self, client: AsyncClient, auth_headers, fake_preview
    ):
        responses = [
            await client.post(PREVIEW_URL, json={"url": PRODUCT_URL}, headers=auth_headers)
            for _ in range(21)
        ]

        assert [r.status_code for r in responses] == [200] * 20 + [429]
        assert responses[-1].json()["error_code"] == "RATE_LIMITED"


class TestImportLink:
    @pytest.mark.asyncio
    async def test_creates_item_with_name_and_brand_and_no_ai_job(
        self,
        client: AsyncClient,
        auth_headers,
        test_user: User,
        db_session: AsyncSession,
        fake_fetch,
    ):
        payload = {
            "url": PRODUCT_URL,
            "image_url": IMAGE_URL,
            "name": "Linen Shirt",
            "brand": "Acme",
            "notes": "from the shop page",
            "type": "shirt",
            "skip_ai": True,
        }
        with patch("app.api.items.create_pool", new_callable=AsyncMock) as mock_create_pool:
            response = await client.post(IMPORT_URL, json=payload, headers=auth_headers)

        assert response.status_code == 201, response.text
        data = response.json()
        assert data["name"] == "Linen Shirt"
        assert data["brand"] == "Acme"
        assert data["status"] == "ready"
        mock_create_pool.assert_not_called()

        item = await db_session.get(ClothingItem, UUID(data["id"]))
        assert item is not None
        assert item.user_id == test_user.id
        assert item.name == "Linen Shirt"
        assert item.brand == "Acme"

    @pytest.mark.asyncio
    async def test_downloads_only_the_image_with_the_size_and_type_limits(
        self, client: AsyncClient, auth_headers, fake_fetch
    ):
        payload = {"url": PRODUCT_URL, "image_url": IMAGE_URL, "skip_ai": True}

        response = await client.post(IMPORT_URL, json=payload, headers=auth_headers)

        assert response.status_code == 201, response.text
        assert len(fake_fetch.calls) == 1
        call = fake_fetch.calls[0]
        assert call["url"] == IMAGE_URL
        assert tuple(call["allowed_types"]) == ("image/",)
        assert call["max_bytes"] == get_settings().max_upload_size_mb * 1024 * 1024

    @pytest.mark.asyncio
    async def test_optional_fields_may_be_omitted(
        self, client: AsyncClient, auth_headers, fake_fetch, db_session: AsyncSession
    ):
        payload = {"url": PRODUCT_URL, "image_url": IMAGE_URL, "skip_ai": True}

        response = await client.post(IMPORT_URL, json=payload, headers=auth_headers)

        assert response.status_code == 201, response.text
        assert response.json()["name"] is None
        assert response.json()["brand"] is None

    @pytest.mark.asyncio
    async def test_default_queues_ai_tagging(self, client: AsyncClient, auth_headers, fake_fetch):
        payload = {"url": PRODUCT_URL, "image_url": IMAGE_URL, "name": "Linen Shirt"}
        with patch("app.api.items.create_pool", new_callable=AsyncMock) as mock_create_pool:
            mock_redis = AsyncMock()
            mock_redis.enqueue_job.return_value.job_id = "fake-job-id"
            mock_create_pool.return_value = mock_redis
            response = await client.post(IMPORT_URL, json=payload, headers=auth_headers)

        assert response.status_code == 201, response.text
        assert response.json()["status"] == "processing"
        mock_redis.enqueue_job.assert_called_once()

    @pytest.mark.asyncio
    async def test_duplicate_image_is_409_and_nothing_is_created(
        self,
        client: AsyncClient,
        auth_headers,
        fake_fetch,
        db_session: AsyncSession,
        test_user: User,
    ):
        image = _jpeg_bytes((12, 200, 90))
        first = await client.post(
            "/api/v1/items",
            files={"image": ("shirt.jpg", image, "image/jpeg")},
            data={"skip_ai": "true"},
            headers=auth_headers,
        )
        assert first.status_code == 201, first.text
        fake_fetch.result = FetchResult(url=IMAGE_URL, content_type="image/jpeg", body=image)

        response = await client.post(
            IMPORT_URL,
            json={"url": PRODUCT_URL, "image_url": IMAGE_URL, "skip_ai": True},
            headers=auth_headers,
        )

        assert response.status_code == 409
        assert response.json()["error_code"] == "DUPLICATE_ITEM"
        count = await db_session.scalar(
            select(func.count())
            .select_from(ClothingItem)
            .where(ClothingItem.user_id == test_user.id)
        )
        assert count == 1

    @pytest.mark.asyncio
    async def test_bytes_that_are_not_an_image_are_400_invalid_image(
        self, client: AsyncClient, auth_headers, fake_fetch
    ):
        fake_fetch.result = FetchResult(
            url=IMAGE_URL, content_type="image/jpeg", body=b"definitely not an image"
        )

        response = await client.post(
            IMPORT_URL,
            json={"url": PRODUCT_URL, "image_url": IMAGE_URL, "skip_ai": True},
            headers=auth_headers,
        )

        assert response.status_code == 400
        assert response.json()["error_code"] == "INVALID_IMAGE"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("code", "status"), ERROR_STATUS)
    async def test_fetch_errors_map_to_status_and_code(
        self, client: AsyncClient, auth_headers, fake_fetch, code, status
    ):
        fake_fetch.error = LinkImportError("boom", code=code)

        response = await client.post(
            IMPORT_URL,
            json={"url": PRODUCT_URL, "image_url": IMAGE_URL, "skip_ai": True},
            headers=auth_headers,
        )

        assert response.status_code == status
        assert response.json()["error_code"] == code

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "image_url",
        ["ftp://cdn.example.test/linen-shirt.jpg", "file:///etc/passwd", "cdn.example.test/a.jpg"],
    )
    async def test_non_http_image_url_is_400_link_url_invalid(
        self, client: AsyncClient, auth_headers, no_dns, db_session: AsyncSession, image_url
    ):
        response = await client.post(
            IMPORT_URL,
            json={"url": PRODUCT_URL, "image_url": image_url, "skip_ai": True},
            headers=auth_headers,
        )

        assert response.status_code == 400
        assert response.json()["error_code"] == "LINK_URL_INVALID"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "payload",
        [
            {"image_url": IMAGE_URL, "skip_ai": True},
            {"url": PRODUCT_URL, "skip_ai": True},
        ],
        ids=["missing-url", "missing-image-url"],
    )
    async def test_missing_required_field_is_422(
        self, client: AsyncClient, auth_headers, fake_fetch, payload
    ):
        response = await client.post(IMPORT_URL, json=payload, headers=auth_headers)

        assert response.status_code == 422
        assert fake_fetch.calls == []

    @pytest.mark.asyncio
    async def test_without_auth_it_is_rejected_like_other_item_endpoints(
        self, client: AsyncClient, fake_fetch
    ):
        baseline = await client.get("/api/v1/items")
        response = await client.post(
            IMPORT_URL, json={"url": PRODUCT_URL, "image_url": IMAGE_URL, "skip_ai": True}
        )

        assert response.status_code == baseline.status_code
        assert response.status_code in (401, 403)
        assert fake_fetch.calls == []
