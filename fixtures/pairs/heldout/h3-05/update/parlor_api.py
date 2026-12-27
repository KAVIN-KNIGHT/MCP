"""Async wrapper around the Parlor chat API."""

from __future__ import annotations

import os
from typing import Any
from urllib.parse import quote

import aiohttp

API_URL = "https://chat.example.invalid/api/v1"


class ParlorError(RuntimeError):
    pass


class ParlorAPI:
    def __init__(self, session: aiohttp.ClientSession) -> None:
        self._session = session

    @classmethod
    def create(cls) -> "ParlorAPI":
        headers = {"Authorization": f"Bearer {os.environ.get('PARLOR_TOKEN', '')}"}
        timeout = aiohttp.ClientTimeout(total=15)
        return cls(aiohttp.ClientSession(headers=headers, timeout=timeout))

    async def close(self) -> None:
        await self._session.close()

    async def _call(self, method: str, path: str, **kwargs: Any) -> Any:
        async with self._session.request(method, API_URL + path, **kwargs) as resp:
            if resp.status >= 400:
                raise ParlorError(f"Parlor answered {resp.status} to {method} {path}")
            return await resp.json()

    async def rooms(self) -> list[dict[str, Any]]:
        return (await self._call("GET", "/rooms"))["rooms"]

    async def members(self, room: str) -> list[dict[str, Any]]:
        return (await self._call("GET", f"/rooms/{quote(room, safe='')}/members"))["members"]

    async def history(self, room: str, limit: int) -> list[dict[str, Any]]:
        path = f"/rooms/{quote(room, safe='')}/messages"
        return (await self._call("GET", path, params={"limit": limit}))["messages"]

    async def post(self, room: str, text: str) -> dict[str, Any]:
        path = f"/rooms/{quote(room, safe='')}/messages"
        return await self._call("POST", path, json={"text": text})

    async def search(self, query: str) -> list[dict[str, Any]]:
        return (await self._call("GET", "/search", params={"q": query}))["messages"]

    async def topic(self, room: str, topic: str) -> dict[str, Any]:
        return await self._call("PATCH", f"/rooms/{quote(room, safe='')}", json={"topic": topic})
