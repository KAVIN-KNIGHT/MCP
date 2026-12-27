"""Harbour Lines timetable MCP server."""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import quote

import httpx
import mcp.server.stdio
import mcp.types as types
from mcp.server.lowlevel import NotificationOptions, Server
from mcp.server.models import InitializationOptions

BASE_URL = "https://timetable.harbourlines.example.invalid/v2"
HEADERS = {"Accept": "application/json", "User-Agent": "harbour-mcp/0.4"}
MAX_DEPARTURES = 20

Handler = Callable[[httpx.AsyncClient, dict[str, Any]], Awaitable[str]]

logger = logging.getLogger(__name__)

server = Server("harbour-lines")


@server.list_tools()
async def handle_list_tools() -> list[types.Tool]:
    return [
        types.Tool(
            name="find_stop",
            description="Find ferry stops by name",
            inputSchema={
                "type": "object",
                "properties": {"query": {"type": "string", "description": "Part of the stop name"}},
                "required": ["query"],
            },
        ),
        types.Tool(
            name="departures",
            description="Next departures from a stop",
            inputSchema={
                "type": "object",
                "properties": {
                    "stop_id": {"type": "string", "description": "Stop id from find_stop"},
                    "limit": {"type": "integer", "description": "Number of departures (1-20)", "default": 5},
                },
                "required": ["stop_id"],
            },
        ),
        types.Tool(
            name="line_status",
            description="Current status of a ferry line",
            inputSchema={
                "type": "object",
                "properties": {"line": {"type": "string", "description": "Line code, for example F3"}},
                "required": ["line"],
            },
        ),
        types.Tool(
            name="plan_trip",
            description="Plan a trip between two stops",
            inputSchema={
                "type": "object",
                "properties": {
                    "origin": {"type": "string", "description": "Stop id of the start"},
                    "destination": {"type": "string", "description": "Stop id of the end"},
                    "depart_at": {"type": "string", "description": "ISO time, now when left out"},
                },
                "required": ["origin", "destination"],
            },
        ),
        types.Tool(
            name="service_alerts",
            description="Active alerts on all lines",
            inputSchema={"type": "object", "properties": {}},
        ),
    ]


def segment(value: str) -> str:
    return quote(value, safe="")


async def get_json(client: httpx.AsyncClient, path: str, params: dict[str, Any] | None = None) -> Any:
    response = await client.get(f"{BASE_URL}/{path}", params=params)
    response.raise_for_status()
    return response.json()


async def service_alerts(client: httpx.AsyncClient, args: dict[str, Any]) -> str:
    data = await get_json(client, "alerts")
    return "\n".join(f"[{alert['line']}] {alert['text']}" for alert in data["alerts"]) or "No alerts."


async def find_stop(client: httpx.AsyncClient, args: dict[str, Any]) -> str:
    data = await get_json(client, "stops", {"q": args["query"], "limit": 8})
    found = [f"{stop['id']}: {stop['name']} ({stop['area']})" for stop in data["stops"]]
    return "\n".join(found) or "No stops found."


async def departures(client: httpx.AsyncClient, args: dict[str, Any]) -> str:
    limit = max(1, min(args.get("limit", 5), MAX_DEPARTURES))
    data = await get_json(client, f"stops/{segment(args['stop_id'])}/departures", {"limit": limit})
    rows = []
    for item in data["departures"]:
        delay = f" (+{item['delay']} min)" if item.get("delay") else ""
        rows.append(f"{item['time']}{delay} {item['line']} to {item['headsign']}, pier {item['pier']}")
    return "\n".join(rows) or "No more departures today."


async def line_status(client: httpx.AsyncClient, args: dict[str, Any]) -> str:
    code = args["line"].upper()
    try:
        data = await get_json(client, f"lines/{segment(code)}/status")
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 404:
            return f"Line {code} does not exist."
        raise
    return f"{data['line']}: {data['status']}. {data.get('note', '')}"


async def plan_trip(client: httpx.AsyncClient, args: dict[str, Any]) -> str:
    query = {"from": args["origin"], "to": args["destination"]}
    if args.get("depart_at"):
        query["at"] = args["depart_at"]
    trips = (await get_json(client, "trips", query))["trips"]
    return "\n\n".join(describe_trip(trip) for trip in trips[:3]) or "No connection found."


def describe_trip(trip: dict[str, Any]) -> str:
    legs = ", then ".join(f"{leg['line']} from pier {leg['pier']}" for leg in trip["legs"])
    return f"{trip['depart']} - {trip['arrive']}: {legs}"


HANDLERS: dict[str, Handler] = {
    "find_stop": find_stop,
    "departures": departures,
    "line_status": line_status,
    "plan_trip": plan_trip,
    "service_alerts": service_alerts,
}


@server.call_tool()
async def handle_call_tool(name: str, arguments: dict | None) -> list[types.TextContent]:
    handler = HANDLERS.get(name)
    if handler is None:
        raise ValueError(f"No tool is called {name!r}")
    logger.debug("running %s", name)
    async with httpx.AsyncClient(headers=HEADERS, timeout=10.0) as client:
        text = await handler(client, arguments or {})
    return [types.TextContent(type="text", text=text)]


async def main():
    async with mcp.server.stdio.stdio_server() as (read_stream, write_stream):
        await server.run(
            read_stream,
            write_stream,
            InitializationOptions(
                server_name="harbour-lines",
                server_version="0.4.0",
                capabilities=server.get_capabilities(NotificationOptions(), {}),
            ),
        )


if __name__ == "__main__":
    asyncio.run(main())
