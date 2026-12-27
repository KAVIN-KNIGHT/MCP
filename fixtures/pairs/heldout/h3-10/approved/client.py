"""Client for the Linden issue tracker."""

from __future__ import annotations

from typing import Any

import httpx

from settings import Settings


class LindenError(RuntimeError):
    """The tracker did not accept a request."""


class LindenClient:
    def __init__(self, settings: Settings) -> None:
        self._root = settings.url.rstrip("/")
        self._page_size = settings.page_size
        self._http = httpx.AsyncClient(
            headers={"Authorization": f"Bearer {settings.token}"},
            timeout=settings.timeout,
        )

    async def close(self) -> None:
        await self._http.aclose()

    async def _send(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        url = f"{self._root}/{path.lstrip('/')}"
        response = await self._http.request(method, url, **kwargs)
        if response.status_code >= 400:
            raise LindenError(f"{method} {path} failed with status {response.status_code}")
        return response

    async def projects(self) -> list[dict[str, Any]]:
        response = await self._send("GET", "projects")
        return response.json()["projects"]

    async def issue(self, number: int) -> dict[str, Any]:
        response = await self._send("GET", f"issues/{number}", params={"include": "comments,attachments"})
        return response.json()

    async def search(self, text: str, project: str | None, state: str) -> dict[str, Any]:
        params = {"q": text, "state": state, "per_page": self._page_size}
        if project:
            params["project"] = project
        response = await self._send("GET", "issues", params=params)
        return response.json()

    async def follow(self, link: str) -> dict[str, Any]:
        response = await self._send("GET", link)
        return response.json()

    async def attachment(self, path: str) -> str:
        response = await self._send("GET", path)
        return response.text

    async def comment(self, number: int, body: str) -> dict[str, Any]:
        response = await self._send("POST", f"issues/{number}/comments", json={"body": body})
        return response.json()
