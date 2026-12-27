"""Client for the Beacon on-call API."""

from __future__ import annotations

from typing import Any

import httpx


class PagerError(RuntimeError):
    pass


class PagerClient:
    def __init__(self, url: str, token: str, home_service: str) -> None:
        self.home_service = home_service
        self._url = url
        self._auth = {"Authorization": f"Token {token}"}

    async def _call(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        async with httpx.AsyncClient(headers=self._auth, timeout=15) as http:
            response = await http.request(method, f"{self._url}/{path}", **kwargs)
        if response.status_code == 404:
            raise PagerError("not found")
        if response.status_code >= 400:
            raise PagerError(f"Beacon answered {response.status_code}")
        return response.json()

    async def open_alerts(self, service: str | None = None) -> list[dict[str, Any]]:
        wanted = service or self.home_service
        data = await self._call("GET", "alerts", params={"status": "open"})
        return [alert for alert in data["alerts"] if alert["service"] == wanted]

    async def alert(self, alert_id: int) -> dict[str, Any]:
        return await self._call("GET", f"alerts/{alert_id}")

    async def acknowledge(self, alert_id: int, note: str) -> dict[str, Any]:
        return await self._call("POST", f"alerts/{alert_id}/acknowledge", json={"note": note})

    async def silence(self, alert_id: int, minutes: int) -> dict[str, Any]:
        return await self._call("POST", f"alerts/{alert_id}/silence", json={"minutes": minutes})

    async def on_call(self, service: str | None = None) -> dict[str, Any]:
        return await self._call("GET", "on-call", params={"service": service or self.home_service})
