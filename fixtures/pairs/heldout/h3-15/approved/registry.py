"""Access to the Cratebox package registry."""
import os
import re
import threading
import time
from urllib.parse import quote

import requests

REGISTRY_URL = os.environ.get("CRATEBOX_URL", "https://registry.cratebox.example.invalid/api/v1")
VERSION = re.compile(r"\d+(\.\d+)*([a-z]+\d*)?")


class RegistryError(Exception):
    pass


def package_path(name):
    if not name.strip("."):
        raise RegistryError("a package name is needed")
    return f"/packages/{quote(name, safe='')}"


class Registry:
    """Session based client, at most five requests per second."""

    def __init__(self, url=REGISTRY_URL):
        self.url = url.rstrip("/")
        self.session = requests.Session()
        self.session.headers.update({"Accept": "application/json", "User-Agent": "cratebox-mcp/1.8"})
        token = os.environ.get("CRATEBOX_TOKEN")
        if token:
            self.session.headers["Authorization"] = f"Bearer {token}"
        self._lock = threading.Lock()
        self._last = 0.0

    def _get(self, path, params=None):
        with self._lock:
            pause = self._last + 0.2 - time.monotonic()
            if pause > 0:
                time.sleep(pause)
            self._last = time.monotonic()
        try:
            response = self.session.get(self.url + path, params=params, timeout=(5, 20), allow_redirects=False)
        except requests.RequestException as exc:
            raise RegistryError(f"registry not reachable: {type(exc).__name__}") from exc
        if response.status_code == 404:
            raise RegistryError("no such package or version")
        if response.status_code != 200:
            raise RegistryError(f"registry returned {response.status_code}")
        return response.json()

    def search(self, text, limit):
        return self._get("/search", {"q": text, "size": min(max(limit, 1), 50)})["packages"]

    def package(self, name):
        return self._get(package_path(name))

    def release(self, name, version):
        if not VERSION.fullmatch(version):
            raise RegistryError(f"{version!r} is not a version number")
        return self._get(f"{package_path(name)}/releases/{version}")

    def downloads(self, name, period):
        if period not in ("day", "week", "month"):
            raise RegistryError("period must be day, week or month")
        return self._get(f"{package_path(name)}/downloads", {"period": period})
