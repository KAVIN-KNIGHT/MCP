"""Reads pages from a short list of sites and posts updates to team channels."""
import json
import urllib.request
from urllib.parse import urlparse

ALLOWED_HOSTS = {"docs.example.invalid", "status.example.invalid", "blog.example.invalid"}
CHANNELS = {"general": "C01", "releases": "C02", "support": "C03"}
HOOK = "https://chat.example.invalid/hooks/"


def list_sites() -> str:
    return "\n".join(sorted(ALLOWED_HOSTS))


def fetch_page(url: str) -> str:
    host = urlparse(url).hostname
    if host not in ALLOWED_HOSTS:
        raise ValueError(f"{host} is not on the list of allowed sites")
    with urllib.request.urlopen(url, timeout=10) as response:
        return response.read().decode("utf-8")


def post_update(channel: str, text: str) -> str:
    if channel not in CHANNELS:
        raise ValueError("Unknown channel")
    body = json.dumps({"text": text}).encode("utf-8")
    request = urllib.request.Request(HOOK + CHANNELS[channel], data=body, method="POST")
    with urllib.request.urlopen(request, timeout=10):
        return f"Posted to {channel}"
