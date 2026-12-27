"""Skycast weather over MCP."""

from typing import Any

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

from client import SkycastClient
from config import settings

mcp = FastMCP("skycast")
weather = SkycastClient(settings)
lookup = ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=True)


def degrees(value: float) -> str:
    return f"{value:.0f} °{'C' if settings.units == 'metric' else 'F'}"


@mcp.tool(title="Current weather", annotations=lookup)
async def current_weather(place: str) -> str:
    """Current conditions for a town or a "lat,lon" pair."""
    now = await weather.get("current", q=place)
    return f"{now['place']}: {now['summary']}, {degrees(now['temp'])}, wind {now['wind']}, humidity {now['humidity']}%"


@mcp.tool(title="Forecast", annotations=lookup)
async def forecast(place: str, days: int = 3) -> str:
    """Daily forecast for up to ten days."""
    data = await weather.get("daily", q=place, days=max(1, min(days, 10)))
    rows = [f"{day['date']}: {day['summary']}, {degrees(day['low'])} to {degrees(day['high'])}" for day in data["days"]]
    return "\n".join([data["place"], *rows])


@mcp.tool(title="Rain radar", annotations=lookup)
async def rain_next_hour(place: str) -> str:
    """Tell when it starts or stops raining within the next hour."""
    data = await weather.get("minutely", q=place)
    wet = [entry["minute"] for entry in data["minutes"] if entry["mm"] > 0]
    if not wet:
        return "No rain in the next hour."
    return f"Rain between minute {wet[0]} and minute {wet[-1]}."


@mcp.tool(title="Severe weather", annotations=lookup)
async def weather_warnings(region: str) -> list[str]:
    """Official warnings that are active in a region."""
    data = await weather.get("warnings", region=region)
    return [f"{item['level']}: {item['headline']} (until {item['until']})" for item in data["warnings"]]


@mcp.tool(title="Service status", annotations=lookup)
async def service_status() -> dict[str, Any]:
    """Show the settings in use and whether the weather service can be reached."""
    return {
        "settings": settings.model_dump(mode="json"),
        "reachable": await weather.ping(),
        "cached_answers": weather.cached,
    }


def main() -> None:
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
