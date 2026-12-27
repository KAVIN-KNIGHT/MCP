"""Access to the Cratebox package registry."""
import os
import re
import threading
import time
from urllib.parse import quote

import httpx

REGISTRY_URL = os.environ.get("CRATEBOX_URL", "https://registry.cratebox.example.invalid/api/v1")
VERSION = re.compile(r"\d+(\.\d+)*([a-z]+\d*)?")
PERIODS = ("day", "week", "month")
MIN_INTERVAL = 0.2


class RegistryError(Exception):
    pass


def default_headers():
    headers = {"Accept": "application/json", "User-Agent": "cratebox-mcp/1.9"}
    token = os.environ.get("CRATEBOX_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


class Registry:
    """Pooled client, at most five requests per second."""

    def __init__(self, url=REGISTRY_URL):
        self.http = httpx.Client(
            base_url=url,
            headers=default_headers(),
            timeout=httpx.Timeout(20, connect=5),
        )
        self._lock = threading.Lock()
        self._last = 0.0

    def _wait(self):
        with self._lock:
            pause = self._last + MIN_INTERVAL - time.monotonic()
            if pause > 0:
                time.sleep(pause)
            self._last = time.monotonic()

    def _get(self, *segments, **params):
        if not all(segment.strip(".") for segment in segments):
            raise RegistryError("the package name is missing")
        path = "/" + "/".join(quote(segment, safe="") for segment in segments)
        self._wait()
        try:
            response = self.http.get(path, params=params)
        except httpx.RequestError as exc:
            raise RegistryError(f"could not reach the registry ({type(exc).__name__})") from exc
        if response.status_code == 404:
            raise RegistryError("this package or version does not exist")
        if response.status_code != 200:
            raise RegistryError(f"the registry returned status {response.status_code}")
        return response.json()

    def search(self, text, limit):
        return self._get("search", q=text, size=min(max(limit, 1), 50))["packages"]

    def package(self, name):
        return self._get("packages", name)

    def release(self, name, version):
        if not VERSION.fullmatch(version):
            raise RegistryError(f"{version!r} is not a version number")
        return self._get("packages", name, "releases", version)

    def downloads(self, name, period):
        if period not in PERIODS:
            raise RegistryError(f"period must be one of {', '.join(PERIODS)}")
        return self._get("packages", name, "downloads", period=period)
