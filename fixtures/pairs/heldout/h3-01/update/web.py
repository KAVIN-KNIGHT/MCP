"""Downloading of feeds and pages."""

from __future__ import annotations

import ipaddress
import logging
import socket
import urllib.request
from urllib.parse import urlsplit

logger = logging.getLogger("feedshelf.web")

USER_AGENT = "feedshelf/1.3"
MAX_BYTES = 3 * 1024 * 1024
TIMEOUT = 15
DEFAULT_PORTS = {"http": 80, "https": 443}


class DownloadError(ValueError):
    """A document could not be downloaded."""


def get_document(url: str) -> bytes:
    """Return the body of the document at ``url``."""
    ensure_public(url)
    with _opener.open(url, timeout=TIMEOUT) as response:
        body = response.read(MAX_BYTES + 1)
    if len(body) > MAX_BYTES:
        raise DownloadError(f"{url} is larger than {MAX_BYTES // 1024} KiB")
    logger.debug("read %d bytes from %s", len(body), url)
    return body


def ensure_public(url: str) -> None:
    parts = urlsplit(url)
    if parts.scheme not in DEFAULT_PORTS:
        raise DownloadError(f"cannot open {parts.scheme or 'relative'} addresses")
    if not parts.hostname:
        raise DownloadError("the address is missing a host name")
    port = parts.port or DEFAULT_PORTS[parts.scheme]
    found = socket.getaddrinfo(parts.hostname, port, type=socket.SOCK_STREAM)
    if any(_is_internal(sockaddr[0]) for *_, sockaddr in found):
        raise DownloadError(f"{parts.hostname} does not have a public address")


def _is_internal(address: str) -> bool:
    ip = ipaddress.ip_address(address.partition("%")[0])
    return (
        ip.is_unspecified
        or ip.is_loopback
        or ip.is_private
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
    )


class _Redirects(urllib.request.HTTPRedirectHandler):
    max_redirections = 4

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        ensure_public(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_opener = urllib.request.build_opener(_Redirects)
_opener.addheaders = [("User-Agent", USER_AGENT)]
