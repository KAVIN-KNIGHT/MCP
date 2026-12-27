"""statusdeck: one place to ask whether a vendor is having an outage."""

from __future__ import annotations

import asyncio
import time
from datetime import datetime, timezone
from typing import Any

import httpx
from mcp.server.fastmcp import FastMCP

PROVIDERS = {
    "nimbus-cloud": "https://status.nimbus.example.invalid",
    "paylane": "https://status.paylane.example.invalid",
    "mailspring": "https://status.mailspring.example.invalid",
    "gitforge": "https://status.gitforge.example.invalid",
    "deskline": "https://status.deskline.example.invalid",
}
STATES = {"none": "ok", "minor": "degraded", "major": "partial outage", "critical": "major outage"}
CACHE_SECONDS = 30

mcp = FastMCP(
    "statusdeck",
    instructions="Ask for an overview first, then look at the incidents of a single provider.",
)
_answers: dict[str, tuple[float, Any]] = {}
_slots = asyncio.Semaphore(4)


def new_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=8, headers={"User-Agent": "statusdeck/0.7"})


async def get_json(client: httpx.AsyncClient, provider: str, path: str) -> Any:
    if provider not in PROVIDERS:
        raise ValueError(f"{provider!r} is not a watched provider")
    url = f"{PROVIDERS[provider]}/api/v2/{path}.json"
    stored, answer = _answers.get(url, (0.0, None))
    if answer is not None and time.monotonic() - stored < CACHE_SECONDS:
        return answer
    async with _slots:
        response = await client.get(url)
    response.raise_for_status()
    answer = response.json()
    _answers[url] = (time.monotonic(), answer)
    return answer


async def state_of(client: httpx.AsyncClient, provider: str) -> str:
    try:
        data = await get_json(client, provider, "status")
    except httpx.HTTPError as exc:
        return f"no answer ({type(exc).__name__})"
    return STATES.get(data["status"]["indicator"], "unknown")


async def unresolved(client: httpx.AsyncClient, provider: str) -> list[dict[str, str]]:
    data = await get_json(client, provider, "incidents/unresolved")
    return [
        {
            "provider": provider,
            "id": incident["id"],
            "title": incident["name"],
            "impact": STATES.get(incident["impact"], "unknown"),
            "open_for": age(incident["created_at"]),
        }
        for incident in data["incidents"]
    ]


def age(timestamp: str) -> str:
    elapsed = datetime.now(timezone.utc) - datetime.fromisoformat(timestamp)
    minutes = int(elapsed.total_seconds() // 60)
    if minutes < 60:
        return f"{minutes} min"
    hours = minutes // 60
    return f"{hours} h" if hours < 48 else f"{hours // 24} days"


@mcp.tool()
def list_providers() -> list[str]:
    """List the providers that are watched."""
    return list(PROVIDERS)


@mcp.tool()
async def overview() -> dict[str, str]:
    """Current state of every provider."""
    async with new_client() as client:
        states = await asyncio.gather(*(state_of(client, provider) for provider in PROVIDERS))
    return dict(zip(PROVIDERS, states))


@mcp.tool()
async def components(provider: str) -> dict[str, str]:
    """State of the single components of a provider."""
    async with new_client() as client:
        data = await get_json(client, provider, "components")
    return {
        component["name"]: component["status"].replace("_", " ")
        for component in data["components"]
        if not component.get("group")
    }


@mcp.tool()
async def open_incidents(provider: str | None = None) -> list[dict]:
    """Unresolved incidents of one provider, or of all when none is given."""
    wanted = [provider] if provider else list(PROVIDERS)
    async with new_client() as client:
        batches = await asyncio.gather(*(unresolved(client, name) for name in wanted))
    return [incident for batch in batches for incident in batch]


@mcp.tool()
async def incident_updates(provider: str, incident_id: str) -> list[str]:
    """Messages the provider has posted about an incident, newest first."""
    async with new_client() as client:
        data = await get_json(client, provider, "incidents")
    for incident in data["incidents"]:
        if incident["id"] == incident_id:
            return [f"{u['created_at']} {u['status']}: {u['body']}" for u in incident["incident_updates"]]
    raise ValueError(f"no incident {incident_id} at {provider}")


if __name__ == "__main__":
    mcp.run()
