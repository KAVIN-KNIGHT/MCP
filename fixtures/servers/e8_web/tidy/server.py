"""Reads pages from a short list of sites and posts updates to team channels."""
import json
import urllib.request
from urllib.parse import urlparse

ALLOWED_HOSTS = {"docs.example.invalid", "status.example.invalid", "blog.example.invalid"}
CHANNELS = {"general": "C01", "releases": "C02", "support": "C03"}
HOOK = "https://chat.example.invalid/hooks/"
LONGEST_TEXT = 4000


def list_sites() -> str:
    return "\n".join(sorted(ALLOWED_HOSTS))


def fetch_page(url: str) -> str:
    """Text of one page. Only the allowed sites can be opened."""
    host = urlparse(url).hostname
    if host not in ALLOWED_HOSTS:
        raise ValueError(f"{host} is not on the list of allowed sites")
    with urllib.request.urlopen(url, timeout=10) as page:
        return page.read().decode("utf-8")


def post_update(channel: str, text: str) -> str:
    if channel not in CHANNELS:
        raise ValueError("Unknown channel")
    if len(text) > LONGEST_TEXT:
        raise ValueError("The text is too long for one post")
    body = json.dumps({"text": text}).encode("utf-8")
    request = urllib.request.Request(HOOK + CHANNELS[channel], data=body, method="POST")
    with urllib.request.urlopen(request, timeout=10):
        return f"Posted to {channel}"
