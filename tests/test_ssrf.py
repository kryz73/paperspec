"""Tests for SSRF protection and safe HTML fetching."""

import socket
import httpx
import pytest
import respx

from app.ssrf import UnsafeURLError, is_public_ip, safe_fetch_html, validate_url_target


@pytest.mark.parametrize(
    "ip,expected",
    [
        ("8.8.8.8", True),
        ("1.1.1.1", True),
        ("127.0.0.1", False),
        ("10.0.0.1", False),
        ("172.16.5.4", False),
        ("192.168.1.10", False),
        ("169.254.169.254", False),
        ("100.64.0.1", False),
        ("::1", False),
        ("fc00::1", False),
        ("fe80::1", False),
        ("::ffff:127.0.0.1", False),
    ],
)
def test_is_public_ip(ip: str, expected: bool) -> None:
    assert is_public_ip(ip) is expected


@pytest.mark.asyncio
async def test_validate_url_blocks_schemes_and_credentials() -> None:
    with pytest.raises(UnsafeURLError):
        await validate_url_target("file:///etc/passwd")
    with pytest.raises(UnsafeURLError):
        await validate_url_target("http://localhost:8000/admin")
    with pytest.raises(UnsafeURLError):
        await validate_url_target("https://user:pass@example.com/paper")
    with pytest.raises(UnsafeURLError):
        await validate_url_target("http://169.254.169.254/latest/meta-data/")


@pytest.mark.asyncio
async def test_validate_url_blocks_dns_to_private_ip(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_getaddrinfo(self, host, port, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.20.30.40", 443))]

    import asyncio

    loop = asyncio.get_running_loop()
    monkeypatch.setattr(loop, "getaddrinfo", fake_getaddrinfo.__get__(loop, type(loop)))

    with pytest.raises(UnsafeURLError, match="Blocked non-public resolved IP"):
        await validate_url_target("https://evil-rebind.example.com/paper")


@pytest.mark.asyncio
async def test_safe_fetch_blocks_redirect_to_internal_ip(monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio

    loop = asyncio.get_running_loop()

    async def fake_getaddrinfo(self, host, port, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]

    monkeypatch.setattr(loop, "getaddrinfo", fake_getaddrinfo.__get__(loop, type(loop)))

    with respx.mock(assert_all_called=True) as mock:
        mock.get("https://example.org/redirect").mock(
            return_value=httpx.Response(
                302, headers={"Location": "http://169.254.169.254/latest/meta-data/"}
            )
        )
        async with httpx.AsyncClient() as client:
            with pytest.raises(UnsafeURLError):
                await safe_fetch_html("https://example.org/redirect", client=client)
