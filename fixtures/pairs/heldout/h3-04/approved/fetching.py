"""HTTP access for the reader tools."""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from dataclasses import dataclass

import httpx

USER_AGENT = "margin-reader/0.4"
MAX_BYTES = 2_000_000
TEXT_TYPES = ("text/", "application/xhtml+xml", "application/xml")


class FetchError(Exception):
    """A page could not be read."""


@dataclass
class Page:
    url: str
    content_type: str
    text: str


async def check_destination(url: httpx.URL) -> None:
    if url.scheme not in ("http", "https"):
        raise FetchError(f"cannot read {url.scheme or 'relative'} URLs")
    port = url.port or (443 if url.scheme == "https" else 80)
    loop = asyncio.get_running_loop()
    try:
        infos = await loop.getaddrinfo(url.host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise FetchError(f"cannot resolve {url.host}") from exc
    for *_, sockaddr in infos:
        ip = ipaddress.ip_address(sockaddr[0].split("%")[0])
        if not ip.is_global or ip.is_multicast:
            raise FetchError(f"{url.host} is not reachable from this server")


async def _before_request(request: httpx.Request) -> None:
    await check_destination(request.url)


def open_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        follow_redirects=True,
        max_redirects=5,
        timeout=httpx.Timeout(20.0, connect=5.0),
        headers={"User-Agent": USER_AGENT},
        event_hooks={"request": [_before_request]},
    )


async def fetch_page(url: str) -> Page:
    async with open_client() as client:
        async with client.stream("GET", url) as response:
            if response.status_code != 200:
                raise FetchError(f"the site answered with status {response.status_code}")
            content_type = response.headers.get("content-type", "")
            if not content_type.startswith(TEXT_TYPES):
                raise FetchError(f"cannot show {content_type or 'unknown'} content")
            body = bytearray()
            async for chunk in response.aiter_bytes():
                body += chunk
                if len(body) > MAX_BYTES:
                    break
            encoding = response.charset_encoding or "utf-8"
    return Page(str(response.url), content_type, bytes(body[:MAX_BYTES]).decode(encoding, "replace"))
