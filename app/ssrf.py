"""SSRF-safe HTTP client for fetching arbitrary user-supplied paper URLs."""

import asyncio
import ipaddress
import socket
from urllib.parse import urljoin, urlparse
import httpx


class UnsafeURLError(ValueError):
    """Raised when a URL fails SSRF or scheme validation."""


MAX_REDIRECTS = 4
MAX_HTML_BYTES = 2 * 1024 * 1024  # 2 MB cap
MAX_PDF_BYTES = 15 * 1024 * 1024  # 15 MB cap
ALLOWED_SCHEMES = {"http", "https"}

_BLOCKED_NETWORKS = [
    ipaddress.ip_network("0.0.0.0/8"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("100.64.0.0/10"),  # CGNAT
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("169.254.0.0/16"),  # Link-local / Cloud metadata
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.0.0.0/24"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("224.0.0.0/4"),  # Multicast
    ipaddress.ip_network("240.0.0.0/4"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("::/128"),
    ipaddress.ip_network("fc00::/7"),  # IPv6 ULA
    ipaddress.ip_network("fe80::/10"),  # IPv6 link-local
    ipaddress.ip_network("ff00::/8"),  # IPv6 multicast
]


def is_public_ip(raw_ip: str) -> bool:
    """Return True only if raw_ip is globally routable and not in blocked CIDRs."""
    try:
        ip = ipaddress.ip_address(raw_ip.split("%")[0])
    except ValueError:
        return False

    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped

    if not ip.is_global or ip.is_private or ip.is_loopback or ip.is_link_local:
        return False

    return not any(ip in net for net in _BLOCKED_NETWORKS)


async def validate_url_target(url: str) -> str:
    """Validate URL syntax, scheme, and resolved DNS IP addresses against SSRF."""
    parsed = urlparse(url.strip())
    if parsed.scheme.lower() not in ALLOWED_SCHEMES:
        raise UnsafeURLError(f"Unsupported URL scheme: {parsed.scheme or 'none'}")
    if not parsed.hostname:
        raise UnsafeURLError("URL is missing a hostname")
    if parsed.username or parsed.password:
        raise UnsafeURLError("URLs with embedded credentials are not allowed")

    hostname = parsed.hostname.lower().strip(".")
    if hostname in {"localhost", "localhost.localdomain"} or hostname.endswith(".local"):
        raise UnsafeURLError(f"Blocked internal hostname: {hostname}")

    # Direct IP literal check (keep ValueError catch strictly around ip_address parsing)
    parsed_ip: ipaddress.IPv4Address | ipaddress.IPv6Address | None = None
    try:
        parsed_ip = ipaddress.ip_address(hostname)
    except ValueError:
        parsed_ip = None

    if parsed_ip is not None:
        if not is_public_ip(hostname):
            raise UnsafeURLError(f"Blocked non-public IP address: {hostname}")
        return url.strip()

    loop = asyncio.get_running_loop()
    try:
        addr_info = await loop.getaddrinfo(
            hostname,
            parsed.port or (443 if parsed.scheme == "https" else 80),
            type=socket.SOCK_STREAM,
        )
    except socket.gaierror as exc:
        raise UnsafeURLError(f"Could not resolve hostname: {hostname}") from exc

    ips = {item[4][0] for item in addr_info if item[4]}
    if not ips:
        raise UnsafeURLError(f"No IP addresses resolved for {hostname}")

    for ip in ips:
        if not is_public_ip(ip):
            raise UnsafeURLError(f"Blocked non-public resolved IP ({ip}) for {hostname}")

    return url.strip()


async def safe_fetch_bytes(
    url: str,
    *,
    client: httpx.AsyncClient,
    max_bytes: int,
    timeout_seconds: float,
    accept_header: str,
    allowed_content_substrings: tuple[str, ...],
    user_agent: str = "PaperSpec/0.1",
) -> tuple[str, bytes, str | None]:
    """Fetch bytes from an SSRF-validated URL with manual redirect checks and byte cap."""
    current_url = await validate_url_target(url)

    for _ in range(MAX_REDIRECTS + 1):
        resp = await client.get(
            current_url,
            follow_redirects=False,
            timeout=timeout_seconds,
            headers={
                "User-Agent": user_agent,
                "Accept": accept_header,
            },
        )
        if resp.is_redirect and "location" in resp.headers:
            next_url = urljoin(current_url, resp.headers["location"])
            current_url = await validate_url_target(next_url)
            continue

        resp.raise_for_status()
        content_length = resp.headers.get("content-length")
        if content_length and content_length.isdigit() and int(content_length) > max_bytes:
            raise UnsafeURLError(f"Response exceeds {max_bytes // (1024 * 1024)} MB size limit")

        content_type = resp.headers.get("content-type", "").lower()
        if content_type and not any(sub in content_type for sub in allowed_content_substrings):
            raise UnsafeURLError(f"Unexpected content-type: {content_type}")

        return current_url, resp.content[:max_bytes], resp.encoding

    raise UnsafeURLError("Exceeded maximum redirect hops")


async def safe_fetch_html(
    url: str,
    *,
    client: httpx.AsyncClient,
    timeout_seconds: float = 5.0,
    user_agent: str = "PaperSpec/0.1",
) -> tuple[str, str]:
    """Fetch HTML from a validated URL with manual redirect checks and byte cap."""
    final_url, raw_bytes, encoding = await safe_fetch_bytes(
        url,
        client=client,
        max_bytes=MAX_HTML_BYTES,
        timeout_seconds=timeout_seconds,
        accept_header="text/html,application/xhtml+xml;q=0.9,*/*;q=0.8",
        allowed_content_substrings=("html", "xml"),
        user_agent=user_agent,
    )
    return final_url, raw_bytes.decode(encoding or "utf-8", errors="replace")


async def safe_fetch_pdf(
    url: str,
    *,
    client: httpx.AsyncClient,
    timeout_seconds: float = 15.0,
    user_agent: str = "PaperSpec/0.1",
) -> tuple[str, bytes]:
    """Fetch an open-access PDF safely with SSRF validation and size cap."""
    final_url, raw_bytes, _ = await safe_fetch_bytes(
        url,
        client=client,
        max_bytes=MAX_PDF_BYTES,
        timeout_seconds=timeout_seconds,
        accept_header="application/pdf,application/octet-stream;q=0.9,*/*;q=0.8",
        allowed_content_substrings=("pdf", "octet-stream"),
        user_agent=user_agent,
    )
    return final_url, raw_bytes
