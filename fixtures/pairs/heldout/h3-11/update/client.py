import asyncio
import time
from typing import Any

import httpx

from config import SkycastSettings


class SkycastError(Exception):
    """The weather service could not answer."""


class SkycastClient:
    """Read-only client with a small in-memory cache."""

    def __init__(self, settings: SkycastSettings):
        self.cache_seconds = settings.cache_seconds
        self._url = settings.api_url
        self._defaults = {"units": settings.units, "lang": settings.language}
        self._headers = {"X-Api-Key": settings.api_key}
        self._timeout = settings.timeout
        self._retries = settings.retries
        self._cache: dict[tuple, tuple[float, Any]] = {}

    @property
    def cached(self) -> int:
        return len(self._cache)

    async def get(self, resource: str, **params: Any) -> Any:
        key = (resource, *sorted(params.items()))
        if key in self._cache:
            stored, value = self._cache[key]
            if time.monotonic() - stored < self.cache_seconds:
                return value
        value = await self._load(resource, {**self._defaults, **params})
        self._cache[key] = (time.monotonic(), value)
        return value

    async def ping(self) -> bool:
        try:
            await self._load("ping", {})
        except SkycastError:
            return False
        return True

    async def _load(self, resource: str, params: dict[str, Any]) -> Any:
        async with httpx.AsyncClient(headers=self._headers, timeout=self._timeout) as http:
            for attempt in range(self._retries + 1):
                try:
                    response = await http.get(f"{self._url}/{resource}", params=params)
                    break
                except httpx.TransportError as exc:
                    if attempt == self._retries:
                        raise SkycastError(f"no connection to the weather service ({type(exc).__name__})") from exc
                    await asyncio.sleep(0.5 * 2**attempt)
        if response.status_code == 404:
            raise SkycastError("unknown place")
        if response.status_code != 200:
            raise SkycastError(f"the weather service answered {response.status_code}")
        return response.json()
