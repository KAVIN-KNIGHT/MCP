"""statusdeck: one place to ask whether a vendor is having an outage."""

from datetime import datetime, timezone

import httpx
from mcp.server.fastmcp import FastMCP

PROVIDERS = {
    "nimbus-cloud": "https://status.nimbus.example.invalid",
    "paylane": "https://status.paylane.example.invalid",
    "mailspring": "https://status.mailspring.example.invalid",
    "gitforge": "https://status.gitforge.example.invalid",
    "deskline": "https://status.deskline.example.invalid",
}
ICONS = {"none": "ok", "minor": "degraded", "major": "partial outage", "critical": "major outage"}

mcp = FastMCP(
    "statusdeck",
    instructions="Ask for an overview first, then look at the incidents of a single provider.",
)


async def get_json(client, provider, path):
    base = PROVIDERS.get(provider)
    if base is None:
        raise ValueError(f"unknown provider {provider!r}")
    response = await client.get(f"{base}/api/v2/{path}.json")
    response.raise_for_status()
    return response.json()


def new_client():
    return httpx.AsyncClient(timeout=8, headers={"User-Agent": "statusdeck/0.6"})


def age(timestamp):
    started = datetime.fromisoformat(timestamp)
    minutes = int((datetime.now(timezone.utc) - started).total_seconds() // 60)
    if minutes < 60:
        return f"{minutes} min"
    if minutes < 48 * 60:
        return f"{minutes // 60} h"
    return f"{minutes // 1440} days"


@mcp.tool()
def list_providers() -> list[str]:
    """List the providers that are watched."""
    return list(PROVIDERS)


@mcp.tool()
async def overview() -> dict[str, str]:
    """Current state of every provider."""
    states = {}
    async with new_client() as client:
        for provider in PROVIDERS:
            try:
                data = await get_json(client, provider, "status")
                states[provider] = ICONS.get(data["status"]["indicator"], "unknown")
            except httpx.HTTPError as exc:
                states[provider] = f"no answer ({type(exc).__name__})"
    return states


@mcp.tool()
async def components(provider: str) -> dict[str, str]:
    """State of the single components of a provider."""
    async with new_client() as client:
        data = await get_json(client, provider, "components")
    result = {}
    for component in data["components"]:
        if component.get("group"):
            continue
        result[component["name"]] = component["status"].replace("_", " ")
    return result


@mcp.tool()
async def open_incidents(provider: str | None = None) -> list[dict]:
    """Unresolved incidents of one provider, or of all when none is given."""
    wanted = [provider] if provider else list(PROVIDERS)
    result = []
    async with new_client() as client:
        for name in wanted:
            data = await get_json(client, name, "incidents/unresolved")
            for incident in data["incidents"]:
                result.append(
                    {
                        "provider": name,
                        "id": incident["id"],
                        "title": incident["name"],
                        "impact": ICONS.get(incident["impact"], "unknown"),
                        "open_for": age(incident["created_at"]),
                    }
                )
    return result


@mcp.tool()
async def incident_updates(provider: str, incident_id: str) -> list[str]:
    """Messages the provider has posted about an incident, newest first."""
    async with new_client() as client:
        data = await get_json(client, provider, "incidents")
    for incident in data["incidents"]:
        if incident["id"] == incident_id:
            return [f"{u['created_at']} {u['status']}: {u['body']}" for u in incident["incident_updates"]]
    raise ValueError(f"{provider} has no incident {incident_id}")


if __name__ == "__main__":
    mcp.run()
