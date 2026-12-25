import json
import secrets
import socket

import httpx
import pytest

from app.services import link_import_service
from app.services.link_import_service import (
    FetchResult,
    LinkImportError,
    ProductPreview,
    fetch,
    is_public_ip,
    parse_product,
    preview,
    validate_url,
)

PUBLIC_IP = "93.184.216.34"
OTHER_PUBLIC_IP = "1.1.1.1"
HTML_TYPES = ("text/html", "application/xhtml+xml")
IMAGE_TYPES = ("image/",)
MAX_BYTES = 1024 * 1024
BASE = "https://shop.example.test/products/1"


class FakeDns:
    """Replacement for link_import_service._resolve; records every lookup."""

    def __init__(self) -> None:
        self.table: dict[str, list[str]] = {}
        self.calls: list[tuple[str, int]] = []
        self.error: BaseException | None = None

    async def __call__(self, host: str, port: int) -> list[str]:
        self.calls.append((host, port))
        if self.error is not None:
            raise self.error
        return self.table.get(host, [PUBLIC_IP])


@pytest.fixture
def dns(monkeypatch: pytest.MonkeyPatch) -> FakeDns:
    fake = FakeDns()
    monkeypatch.setattr(link_import_service, "_resolve", fake)
    return fake


def _html(body: str = "<html></html>", content_type: str = "text/html; charset=utf-8"):
    return httpx.Response(200, headers={"content-type": content_type}, content=body.encode())


def _redirect(location: str, status: int = 302) -> httpx.Response:
    return httpx.Response(status, headers={"location": location}, content=b"")


def _page(*head: str) -> str:
    return "<html><head>" + "".join(head) + "</head><body></body></html>"


def _jsonld(data: object) -> str:
    return f'<script type="application/ld+json">{json.dumps(data)}</script>'


def _og(prop: str, content: str) -> str:
    return f'<meta property="{prop}" content="{content}">'


async def _fetch(url: str, handler, *, max_bytes: int = MAX_BYTES, allowed=HTML_TYPES):
    return await fetch(
        url,
        max_bytes=max_bytes,
        allowed_types=allowed,
        transport=httpx.MockTransport(handler),
    )


def _code_of(exc_info: pytest.ExceptionInfo[LinkImportError]) -> str:
    return exc_info.value.code


class TestValidateUrl:
    @pytest.mark.parametrize(
        "url",
        [
            "https://shop.example.test/p/1",
            "http://shop.example.test",
            "https://shop.example.test:8443/x",
        ],
    )
    def test_accepts_http_and_https_with_a_host(self, url):
        result = validate_url(url)

        assert isinstance(result, httpx.URL)
        assert result.host == "shop.example.test"

    @pytest.mark.parametrize(
        "url",
        [
            "file:///etc/passwd",
            "ftp://shop.example.test/item.jpg",
            "javascript:alert(1)",
            "shop.example.test/p/1",
            "https:///no-host",
            "https://shop.example.test:0/",
            "https://shop.example.test:70000/",
        ],
        ids=["file", "ftp", "javascript", "no-scheme", "no-host", "port-zero", "port-too-big"],
    )
    def test_rejects_bad_scheme_host_or_port(self, url):
        with pytest.raises(LinkImportError) as exc:
            validate_url(url)

        assert _code_of(exc) == "LINK_URL_INVALID"

    def test_rejects_embedded_credentials(self):
        password = secrets.token_urlsafe(12)

        with pytest.raises(LinkImportError) as exc:
            validate_url(f"https://shopper:{password}@shop.example.test/p/1")

        assert _code_of(exc) == "LINK_URL_INVALID"

    def test_accepts_a_url_of_exactly_2048_characters(self):
        url = "https://shop.example.test/" + "a" * (2048 - len("https://shop.example.test/"))

        assert len(url) == 2048
        assert validate_url(url).host == "shop.example.test"

    def test_rejects_a_url_longer_than_2048_characters(self):
        url = "https://shop.example.test/" + "a" * (2049 - len("https://shop.example.test/"))

        with pytest.raises(LinkImportError) as exc:
            validate_url(url)

        assert _code_of(exc) == "LINK_URL_INVALID"


class TestIsPublicIp:
    @pytest.mark.parametrize(
        ("ip", "public"),
        [
            ("93.184.216.34", True),
            ("8.8.8.8", True),
            ("2606:4700:4700::1111", True),
            ("100.128.0.1", True),
            ("172.32.0.1", True),
            ("127.0.0.1", False),
            ("10.0.0.1", False),
            ("172.16.0.1", False),
            ("192.168.1.1", False),
            ("169.254.169.254", False),
            ("0.0.0.0", False),
            ("224.0.0.1", False),
            ("240.0.0.1", False),
            ("100.64.0.1", False),
            ("100.127.255.255", False),
            ("::1", False),
            ("::", False),
            ("fc00::1", False),
            ("fd12:3456::1", False),
            ("fe80::1", False),
            ("::ffff:127.0.0.1", False),
            ("::ffff:8.8.8.8", False),
        ],
    )
    def test_public_and_non_public_addresses(self, ip, public):
        assert is_public_ip(ip) is public


class TestFetchAddressChecks:
    @pytest.mark.parametrize(
        "url",
        [
            "http://127.0.0.1/",
            "http://169.254.169.254/latest/meta-data/",
            "http://10.0.0.1/",
            "http://0.0.0.0/",
            "http://[::1]/",
            "http://[fd00::1]/",
        ],
    )
    async def test_literal_non_public_host_is_blocked_without_a_request(self, dns, url):
        calls = []

        async def handler(request):
            calls.append(request)
            return _html()

        with pytest.raises(LinkImportError) as exc:
            await _fetch(url, handler)

        assert _code_of(exc) == "LINK_URL_BLOCKED"
        assert calls == []

    async def test_one_non_public_resolved_address_blocks_the_host(self, dns):
        dns.table["mixed.example.test"] = [PUBLIC_IP, "10.1.2.3"]
        calls = []

        async def handler(request):
            calls.append(request)
            return _html()

        with pytest.raises(LinkImportError) as exc:
            await _fetch("https://mixed.example.test/p", handler)

        assert _code_of(exc) == "LINK_URL_BLOCKED"
        assert calls == []

    async def test_redirect_to_a_private_address_is_blocked(self, dns):
        dns.table["internal.example.test"] = ["10.0.0.5"]
        calls = []

        async def handler(request):
            calls.append(request)
            return _redirect("https://internal.example.test/admin")

        with pytest.raises(LinkImportError) as exc:
            await _fetch(BASE, handler)

        assert _code_of(exc) == "LINK_URL_BLOCKED"
        assert len(calls) == 1

    async def test_redirect_to_a_file_scheme_is_rejected(self, dns):
        async def handler(request):
            return _redirect("file:///etc/passwd")

        with pytest.raises(LinkImportError) as exc:
            await _fetch(BASE, handler)

        assert _code_of(exc) == "LINK_URL_INVALID"

    async def test_redirect_to_another_public_host_is_allowed_and_revalidated(self, dns):
        dns.table["cdn.example.test"] = [OTHER_PUBLIC_IP]
        seen: list[tuple[str, str]] = []

        async def handler(request):
            seen.append((str(request.url.host), request.headers["host"]))
            if len(seen) == 1:
                return _redirect("https://cdn.example.test/final")
            return _html("<html>final</html>")

        result = await _fetch(BASE, handler)

        assert result.body == b"<html>final</html>"
        assert result.content_type.startswith("text/html")
        assert seen == [(PUBLIC_IP, "shop.example.test"), (OTHER_PUBLIC_IP, "cdn.example.test")]
        assert dns.calls[-1][0] == "cdn.example.test"

    async def test_dns_failure_is_a_fetch_error(self, dns):
        dns.error = socket.gaierror(-2, "Name or service not known")
        calls = []

        async def handler(request):
            calls.append(request)
            return _html()

        with pytest.raises(LinkImportError) as exc:
            await _fetch(BASE, handler)

        assert _code_of(exc) == "LINK_FETCH_FAILED"
        assert calls == []

    async def test_request_is_pinned_to_the_validated_ip_with_original_host(self, dns):
        dns.table["shop.example.test"] = [PUBLIC_IP]
        seen: dict[str, object] = {}

        async def handler(request):
            sni = request.extensions.get("sni_hostname")
            seen["host"] = request.url.host
            seen["header"] = request.headers["host"]
            seen["sni"] = sni.decode() if isinstance(sni, bytes) else sni
            return _html()

        await _fetch(BASE, handler)

        assert seen == {
            "host": PUBLIC_IP,
            "header": "shop.example.test",
            "sni": "shop.example.test",
        }

    async def test_request_carries_a_generic_user_agent_and_no_cookies(self, dns):
        seen: dict[str, str] = {}

        async def handler(request):
            seen["user-agent"] = request.headers.get("user-agent", "")
            seen["cookie"] = request.headers.get("cookie", "")
            return _html()

        await _fetch(BASE, handler)

        assert seen["user-agent"]
        assert "bot" not in seen["user-agent"].lower()
        assert seen["cookie"] == ""


class TestFetchRedirects:
    @pytest.mark.parametrize(
        ("hops", "outcome"),
        [(5, "ok"), (6, "LINK_FETCH_FAILED")],
        ids=["five-allowed", "sixth-refused"],
    )
    async def test_redirect_limit_is_five(self, dns, hops, outcome):
        async def handler(request):
            index = int(request.url.path.rsplit("/", 1)[-1])
            if index < hops:
                return _redirect(f"https://shop.example.test/hop/{index + 1}")
            return _html("<html>done</html>")

        if outcome == "ok":
            result = await _fetch("https://shop.example.test/hop/0", handler)
            assert result.body == b"<html>done</html>"
        else:
            with pytest.raises(LinkImportError) as exc:
                await _fetch("https://shop.example.test/hop/0", handler)
            assert _code_of(exc) == outcome


class TestFetchResponses:
    async def test_returns_body_and_content_type_for_an_allowed_type(self, dns):
        async def handler(request):
            return _html("<html><body>ok</body></html>")

        result = await _fetch(BASE, handler)

        assert isinstance(result, FetchResult)
        assert result.body == b"<html><body>ok</body></html>"
        assert result.content_type.startswith("text/html")

    async def test_body_of_exactly_max_bytes_is_accepted(self, dns):
        body = b"x" * 100

        async def handler(request):
            return httpx.Response(200, headers={"content-type": "text/html"}, content=body)

        result = await _fetch(BASE, handler, max_bytes=100)

        assert result.body == body

    async def test_declared_length_over_the_limit_is_refused(self, dns):
        async def handler(request):
            return httpx.Response(
                200,
                headers={"content-type": "text/html", "content-length": "10000000"},
                content=b"<html></html>",
            )

        with pytest.raises(LinkImportError) as exc:
            await _fetch(BASE, handler, max_bytes=1000)

        assert _code_of(exc) == "LINK_TOO_LARGE"

    async def test_body_over_the_limit_is_cut_while_streaming(self, dns):
        class CountingStream(httpx.AsyncByteStream):
            def __init__(self) -> None:
                self.yielded = 0

            async def __aiter__(self):
                for _ in range(1000):
                    self.yielded += 1
                    yield b"x" * 1024

        stream = CountingStream()

        async def handler(request):
            return httpx.Response(200, headers={"content-type": "text/html"}, stream=stream)

        with pytest.raises(LinkImportError) as exc:
            await _fetch(BASE, handler, max_bytes=10_000)

        assert _code_of(exc) == "LINK_TOO_LARGE"
        assert stream.yielded < 20

    @pytest.mark.parametrize(
        "content_type",
        ["application/json", "text/plain", None],
        ids=["json", "plain-text", "missing"],
    )
    async def test_content_type_outside_the_allowed_prefixes_is_refused(self, dns, content_type):
        async def handler(request):
            headers = {} if content_type is None else {"content-type": content_type}
            return httpx.Response(200, headers=headers, content=b"{}")

        with pytest.raises(LinkImportError) as exc:
            await _fetch(BASE, handler)

        assert _code_of(exc) == "LINK_CONTENT_TYPE"

    async def test_html_response_is_refused_when_only_images_are_allowed(self, dns):
        async def handler(request):
            return _html()

        with pytest.raises(LinkImportError) as exc:
            await _fetch(BASE, handler, allowed=IMAGE_TYPES)

        assert _code_of(exc) == "LINK_CONTENT_TYPE"

    @pytest.mark.parametrize("status", [401, 403, 404, 429, 500])
    async def test_http_error_status_is_a_fetch_failure(self, dns, status):
        async def handler(request):
            return httpx.Response(status, headers={"content-type": "text/html"}, content=b"no")

        with pytest.raises(LinkImportError) as exc:
            await _fetch(BASE, handler)

        assert _code_of(exc) == "LINK_FETCH_FAILED"

    @pytest.mark.parametrize(
        "error",
        [
            httpx.ConnectTimeout("timed out"),
            httpx.ReadTimeout("timed out"),
            httpx.ConnectError("connection refused"),
        ],
        ids=["connect-timeout", "read-timeout", "connect-error"],
    )
    async def test_timeouts_and_connection_errors_are_fetch_failures(self, dns, error):
        async def handler(request):
            raise error

        with pytest.raises(LinkImportError) as exc:
            await _fetch(BASE, handler)

        assert _code_of(exc) == "LINK_FETCH_FAILED"


class TestParseProduct:
    def test_json_ld_product_fields(self):
        html = _page(
            _jsonld(
                {
                    "@context": "https://schema.org",
                    "@type": "Product",
                    "name": "Blue Oxford Shirt",
                    "brand": {"@type": "Brand", "name": "Acme"},
                    "image": "https://cdn.example.test/a.jpg",
                }
            )
        )

        result = parse_product(html, BASE)

        assert result == ProductPreview(
            name="Blue Oxford Shirt",
            brand="Acme",
            images=["https://cdn.example.test/a.jpg"],
        )

    def test_product_inside_graph(self):
        html = _page(
            _jsonld(
                {
                    "@graph": [
                        {"@type": "WebPage", "name": "Not the product"},
                        {"@type": "Product", "name": "Graph Shirt", "brand": "Acme"},
                    ]
                }
            )
        )

        result = parse_product(html, BASE)

        assert result.name == "Graph Shirt"
        assert result.brand == "Acme"

    def test_type_as_a_list_containing_product(self):
        html = _page(_jsonld({"@type": ["Thing", "Product"], "name": "Listed Type"}))

        assert parse_product(html, BASE).name == "Listed Type"

    def test_brand_as_a_plain_string(self):
        html = _page(_jsonld({"@type": "Product", "name": "Shirt", "brand": "Acme"}))

        assert parse_product(html, BASE).brand == "Acme"

    def test_image_as_a_list_keeps_order(self):
        html = _page(
            _jsonld(
                {
                    "@type": "Product",
                    "image": ["https://cdn.example.test/1.jpg", "https://cdn.example.test/2.jpg"],
                }
            )
        )

        assert parse_product(html, BASE).images == [
            "https://cdn.example.test/1.jpg",
            "https://cdn.example.test/2.jpg",
        ]

    def test_image_object_uses_its_url(self):
        html = _page(
            _jsonld(
                {
                    "@type": "Product",
                    "image": {"@type": "ImageObject", "url": "https://cdn.example.test/3.jpg"},
                }
            )
        )

        assert parse_product(html, BASE).images == ["https://cdn.example.test/3.jpg"]

    def test_open_graph_only(self):
        html = _page(
            _og("og:title", "Linen Shirt"),
            _og("og:image", "https://cdn.example.test/og.jpg"),
            _og("og:image:secure_url", "https://cdn.example.test/og-secure.jpg"),
        )

        result = parse_product(html, BASE)

        assert result.name == "Linen Shirt"
        assert result.images == [
            "https://cdn.example.test/og.jpg",
            "https://cdn.example.test/og-secure.jpg",
        ]

    def test_product_brand_meta_wins_over_site_name(self):
        html = _page(_og("og:site_name", "Big Shop"), _og("product:brand", "Acme"))

        assert parse_product(html, BASE).brand == "Acme"

    def test_site_name_is_the_brand_only_when_no_other_brand(self):
        html = _page(_og("og:title", "Linen Shirt"), _og("og:site_name", "Big Shop"))

        assert parse_product(html, BASE).brand == "Big Shop"

    def test_json_ld_wins_over_open_graph_for_name_and_brand(self):
        html = _page(
            _jsonld({"@type": "Product", "name": "JSON Name", "brand": "JSON Brand"}),
            _og("og:title", "OG Title"),
            _og("og:site_name", "OG Site"),
            _og("product:brand", "OG Brand"),
        )

        result = parse_product(html, BASE)

        assert (result.name, result.brand) == ("JSON Name", "JSON Brand")

    def test_json_ld_images_come_before_open_graph_images(self):
        html = _page(
            _jsonld({"@type": "Product", "image": "https://cdn.example.test/json.jpg"}),
            _og("og:image", "https://cdn.example.test/og.jpg"),
        )

        assert parse_product(html, BASE).images == [
            "https://cdn.example.test/json.jpg",
            "https://cdn.example.test/og.jpg",
        ]

    def test_duplicate_images_are_listed_once(self):
        same = "https://cdn.example.test/same.jpg"
        html = _page(
            _jsonld({"@type": "Product", "image": same}),
            _og("og:image", same),
            _og("og:image:secure_url", same),
            f'<meta name="twitter:image" content="{same}">',
        )

        assert parse_product(html, BASE).images == [same]

    def test_twitter_image_is_collected(self):
        html = _page('<meta name="twitter:image" content="https://cdn.example.test/tw.jpg">')

        assert parse_product(html, BASE).images == ["https://cdn.example.test/tw.jpg"]

    def test_relative_image_urls_resolve_against_the_page(self):
        html = _page(
            _jsonld({"@type": "Product", "image": ["/img/a.jpg", "b.jpg"]}),
        )

        assert parse_product(html, BASE).images == [
            "https://shop.example.test/img/a.jpg",
            "https://shop.example.test/products/b.jpg",
        ]

    def test_only_http_and_https_images_are_kept(self):
        html = _page(
            _jsonld(
                {
                    "@type": "Product",
                    "image": [
                        "data:image/png;base64,iVBORw0KGgo=",
                        "javascript:alert(1)",
                        "ftp://cdn.example.test/x.jpg",
                        "https://cdn.example.test/ok.jpg",
                    ],
                }
            )
        )

        assert parse_product(html, BASE).images == ["https://cdn.example.test/ok.jpg"]

    def test_at_most_ten_images_are_returned(self):
        urls = [f"https://cdn.example.test/{i}.jpg" for i in range(12)]
        html = _page(_jsonld({"@type": "Product", "image": urls}))

        assert parse_product(html, BASE).images == urls[:10]

    def test_broken_json_ld_is_ignored(self):
        html = _page(
            '<script type="application/ld+json">{"@type": "Product", "name": </script>',
            _og("og:title", "Fallback Title"),
        )

        result = parse_product(html, BASE)

        assert result.name == "Fallback Title"
        assert result.images == []

    def test_page_without_product_data_gives_empty_preview(self):
        result = parse_product("<html><body>nothing here</body></html>", BASE)

        assert result == ProductPreview(name=None, brand=None, images=[])


class TestPreview:
    async def test_returns_product_candidates_from_the_page(self, dns):
        html = _page(
            _jsonld({"@type": "Product", "name": "Wool Coat", "image": "/img/coat.jpg"}),
        )

        async def handler(request):
            return _html(html)

        result = await preview(BASE, transport=httpx.MockTransport(handler))

        assert result.name == "Wool Coat"
        assert result.images == ["https://shop.example.test/img/coat.jpg"]

    async def test_page_without_images_is_no_data(self, dns):
        async def handler(request):
            return _html(_page(_og("og:title", "Title Only")))

        with pytest.raises(LinkImportError) as exc:
            await preview(BASE, transport=httpx.MockTransport(handler))

        assert _code_of(exc) == "LINK_NO_DATA"

    async def test_non_html_page_is_refused(self, dns):
        async def handler(request):
            return httpx.Response(
                200, headers={"content-type": "application/pdf"}, content=b"%PDF-1.4"
            )

        with pytest.raises(LinkImportError) as exc:
            await preview(BASE, transport=httpx.MockTransport(handler))

        assert _code_of(exc) == "LINK_CONTENT_TYPE"

    async def test_page_over_two_megabytes_is_too_large(self, dns):
        big = b"<html>" + b"a" * (3 * 1024 * 1024)

        async def handler(request):
            return httpx.Response(200, headers={"content-type": "text/html"}, content=big)

        with pytest.raises(LinkImportError) as exc:
            await preview(BASE, transport=httpx.MockTransport(handler))

        assert _code_of(exc) == "LINK_TOO_LARGE"

    async def test_invalid_url_is_refused_before_any_request(self, dns):
        calls = []

        async def handler(request):
            calls.append(request)
            return _html()

        with pytest.raises(LinkImportError) as exc:
            await preview("ftp://shop.example.test/p", transport=httpx.MockTransport(handler))

        assert _code_of(exc) == "LINK_URL_INVALID"
        assert calls == []
