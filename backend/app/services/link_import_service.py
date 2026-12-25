"""Read a product page or image link: validate the URL, fetch it safely, and extract product data."""

import asyncio
import ipaddress
import json
import re
import socket
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx

from app.config import get_settings
from app.utils.errors import Coded

MAX_URL_LENGTH = 2048
MAX_REDIRECTS = 5
MAX_IMAGES = 10
MAX_TEXT_LENGTH = 100
MB = 1024 * 1024
HTML_TYPES = ("text/html", "application/xhtml+xml")
IMAGE_TYPES = ("image/",)
REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
ALLOWED_SCHEMES = ("http", "https")
CGNAT_NETWORK = ipaddress.ip_network("100.64.0.0/10")
# IPv6 ranges that embed an IPv4 address (NAT64, IPv4-compatible) and could reach internal hosts.
EMBEDDED_IPV4_NETWORKS = tuple(
    ipaddress.ip_network(cidr) for cidr in ("64:ff9b::/96", "64:ff9b:1::/48", "::/96")
)
USER_AGENT = "Mozilla/5.0 (compatible; wardrowbe-link-import/1.0)"
ACCEPT = "text/html,application/xhtml+xml,image/*;q=0.8,*/*;q=0.5"
CHARSET_PATTERN = re.compile(r"charset=\"?([\w.:-]+)", re.IGNORECASE)


class LinkImportError(Coded, Exception):
    code = "LINK_FETCH_FAILED"


@dataclass(frozen=True)
class FetchResult:
    url: str
    content_type: str
    body: bytes


@dataclass
class ProductPreview:
    name: str | None
    brand: str | None
    images: list[str] = field(default_factory=list)


def validate_url(raw: str) -> httpx.URL:
    if len(raw) > MAX_URL_LENGTH:
        raise LinkImportError("URL is longer than 2048 characters", code="LINK_URL_INVALID")
    try:
        url = httpx.URL(raw)
    except httpx.InvalidURL as exc:
        raise LinkImportError("URL could not be parsed", code="LINK_URL_INVALID") from exc
    if url.scheme not in ALLOWED_SCHEMES or not url.host:
        raise LinkImportError("URL must be http or https with a host", code="LINK_URL_INVALID")
    if url.userinfo:
        raise LinkImportError("URL must not contain credentials", code="LINK_URL_INVALID")
    if url.port is not None and not 1 <= url.port <= 65535:
        raise LinkImportError("URL port is out of range", code="LINK_URL_INVALID")
    return url


def is_public_ip(address: str) -> bool:
    ip = ipaddress.ip_address(address)
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        # Mapped addresses are refused outright: they reach IPv4 hosts through an IPv6 socket.
        return False
    if ip in CGNAT_NETWORK or any(ip in network for network in EMBEDDED_IPV4_NETWORKS):
        return False
    if (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    ):
        return False
    return ip.is_global


async def _resolve(host: str, port: int) -> list[str]:
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return [str(info[4][0]) for info in infos]


def _port_of(url: httpx.URL) -> int:
    if url.port is not None:
        return url.port
    return 443 if url.scheme == "https" else 80


async def _checked_address(url: httpx.URL) -> str:
    """Return one validated IP for the URL host; every resolved address must be public."""
    host = url.host
    try:
        ipaddress.ip_address(host)
        addresses = [host]
    except ValueError:
        try:
            addresses = await _resolve(host, _port_of(url))
        except OSError as exc:
            raise LinkImportError("host could not be resolved", code="LINK_FETCH_FAILED") from exc
    if not addresses:
        raise LinkImportError("host resolved to no addresses", code="LINK_FETCH_FAILED")
    if not all(is_public_ip(address) for address in addresses):
        raise LinkImportError("host resolves to a non-public address", code="LINK_URL_BLOCKED")
    return addresses[0]


def _request_headers(url: httpx.URL) -> dict[str, str]:
    # identity: a compressed body would be inflated per chunk before the size limit is counted.
    return {
        "Host": url.netloc.decode("ascii"),
        "Accept": ACCEPT,
        "Accept-Encoding": "identity",
        "User-Agent": USER_AGENT,
    }


def _redirect_target(current: httpx.URL, location: str) -> httpx.URL:
    try:
        joined = current.join(location)
    except httpx.InvalidURL as exc:
        raise LinkImportError(
            "redirect target could not be parsed", code="LINK_URL_INVALID"
        ) from exc
    return validate_url(str(joined))


async def _read_body(
    response: httpx.Response, final: httpx.URL, *, max_bytes: int, allowed_types: tuple[str, ...]
) -> FetchResult:
    if not 200 <= response.status_code < 300:
        raise LinkImportError("server answered with an error status", code="LINK_FETCH_FAILED")
    content_type = response.headers.get("content-type", "")
    if not content_type.lower().startswith(allowed_types):
        raise LinkImportError("content type is not importable", code="LINK_CONTENT_TYPE")
    declared = response.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > max_bytes:
        raise LinkImportError("declared body is too large", code="LINK_TOO_LARGE")
    body = bytearray()
    async for chunk in response.aiter_bytes():
        body.extend(chunk)
        if len(body) > max_bytes:
            raise LinkImportError("body is too large", code="LINK_TOO_LARGE")
    return FetchResult(url=str(final), content_type=content_type, body=bytes(body))


async def _get_following_redirects(
    client: httpx.AsyncClient,
    target: httpx.URL,
    *,
    max_bytes: int,
    allowed_types: tuple[str, ...],
) -> FetchResult:
    current = target
    for hop in range(MAX_REDIRECTS + 1):
        ip = await _checked_address(current)
        async with client.stream(
            "GET",
            current.copy_with(host=ip),
            headers=_request_headers(current),
            extensions={"sni_hostname": current.host},
        ) as response:
            if response.status_code in REDIRECT_STATUSES:
                location = response.headers.get("location")
                if location is None or hop == MAX_REDIRECTS:
                    raise LinkImportError(
                        "redirect could not be followed", code="LINK_FETCH_FAILED"
                    )
                current = _redirect_target(current, location)
                client.cookies.clear()
                continue
            return await _read_body(
                response, current, max_bytes=max_bytes, allowed_types=allowed_types
            )
    raise LinkImportError("too many redirects", code="LINK_FETCH_FAILED")


async def fetch(
    url: str,
    *,
    max_bytes: int,
    allowed_types: tuple[str, ...],
    transport: httpx.AsyncBaseTransport | None = None,
) -> FetchResult:
    timeout = get_settings().link_import_timeout_seconds
    target = validate_url(url)
    try:
        async with asyncio.timeout(timeout):
            async with httpx.AsyncClient(
                transport=transport,
                follow_redirects=False,
                timeout=timeout,
                trust_env=False,
            ) as client:
                return await _get_following_redirects(
                    client, target, max_bytes=max_bytes, allowed_types=allowed_types
                )
    except TimeoutError as exc:
        raise LinkImportError("download timed out", code="LINK_FETCH_FAILED") from exc
    except httpx.HTTPError as exc:
        raise LinkImportError("download failed", code="LINK_FETCH_FAILED") from exc


class _PageScanner(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.json_ld: list[str] = []
        self.meta: dict[str, list[str]] = {}
        self._in_json_ld = False
        self._buffer: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        if tag == "script" and (values.get("type") or "").strip().lower() == "application/ld+json":
            self._in_json_ld = True
            self._buffer = []
        elif tag == "meta":
            key = values.get("property") or values.get("name")
            content = values.get("content")
            if key and content:
                self.meta.setdefault(key.lower(), []).append(content.strip())

    def handle_endtag(self, tag: str) -> None:
        if tag == "script" and self._in_json_ld:
            self.json_ld.append("".join(self._buffer))
            self._in_json_ld = False

    def handle_data(self, data: str) -> None:
        if self._in_json_ld:
            self._buffer.append(data)


def _products(node: Any) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    for item in node if isinstance(node, list) else [node]:
        if not isinstance(item, dict):
            continue
        if "@graph" in item:
            found.extend(_products(item["@graph"]))
        kinds = item.get("@type")
        if "Product" in (kinds if isinstance(kinds, list) else [kinds]):
            found.append(item)
    return found


def _json_ld_products(raw: str) -> list[dict[str, Any]]:
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        return []
    try:
        return _products(data)
    except RecursionError:
        return []


def _text(value: Any) -> str | None:
    if isinstance(value, str):
        stripped = value.strip()[:MAX_TEXT_LENGTH]
        return stripped or None
    if isinstance(value, dict):
        return _text(value.get("name"))
    if isinstance(value, list):
        for item in value:
            text = _text(item)
            if text:
                return text
    return None


def _image_urls(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        url = value.get("url")
        return [url] if isinstance(url, str) else []
    if isinstance(value, list):
        return [url for item in value for url in _image_urls(item)]
    return []


def _first(meta: dict[str, list[str]], key: str) -> str | None:
    values = meta.get(key)
    return _text(values[0]) if values else None


def _absolute_images(raw_urls: list[str], base_url: str) -> list[str]:
    images: list[str] = []
    for raw in raw_urls:
        value = raw.strip()
        if not value:
            continue
        try:
            absolute = urljoin(base_url, value)
            scheme = urlsplit(absolute).scheme
        except ValueError:
            continue
        if scheme not in ALLOWED_SCHEMES or absolute in images:
            continue
        images.append(absolute)
        if len(images) == MAX_IMAGES:
            break
    return images


def parse_product(html: str, base_url: str) -> ProductPreview:
    scanner = _PageScanner()
    scanner.feed(html)
    scanner.close()
    products = [item for block in scanner.json_ld for item in _json_ld_products(block)]
    primary = products[0] if products else {}

    name = _text(primary.get("name")) or _first(scanner.meta, "og:title")
    brand = (
        _text(primary.get("brand"))
        or _first(scanner.meta, "product:brand")
        or _first(scanner.meta, "og:site_name")
    )

    raw_urls: list[str] = []
    for product in products:
        raw_urls.extend(_image_urls(product.get("image")))
    for key in ("og:image", "og:image:secure_url", "twitter:image"):
        raw_urls.extend(scanner.meta.get(key, []))

    return ProductPreview(
        name=name,
        brand=brand,
        images=_absolute_images(raw_urls, base_url),
    )


def _decode(result: FetchResult) -> str:
    match = CHARSET_PATTERN.search(result.content_type)
    encoding = match.group(1) if match else "utf-8"
    try:
        return result.body.decode(encoding, errors="replace")
    except LookupError:
        return result.body.decode("utf-8", errors="replace")


async def preview(url: str, *, transport: httpx.AsyncBaseTransport | None = None) -> ProductPreview:
    max_bytes = get_settings().link_import_max_html_mb * MB
    result = await fetch(url, max_bytes=max_bytes, allowed_types=HTML_TYPES, transport=transport)
    product = parse_product(_decode(result), result.url)
    if not product.images:
        raise LinkImportError("page has no product images", code="LINK_NO_DATA")
    return product
