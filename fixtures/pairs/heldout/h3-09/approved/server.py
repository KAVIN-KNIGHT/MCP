"""Harbour Lines timetable MCP server."""

import asyncio
from urllib.parse import quote

import httpx
import mcp.server.stdio
import mcp.types as types
from mcp.server.lowlevel import NotificationOptions, Server
from mcp.server.models import InitializationOptions

BASE_URL = "https://timetable.harbourlines.example.invalid/v2"
HEADERS = {"Accept": "application/json", "User-Agent": "harbour-mcp/0.3"}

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


@server.call_tool()
async def handle_call_tool(name: str, arguments: dict | None) -> list[types.TextContent]:
    args = arguments or {}
    async with httpx.AsyncClient(headers=HEADERS, timeout=10.0) as client:
        if name == "find_stop":
            r = await client.get(f"{BASE_URL}/stops", params={"q": args["query"], "limit": 8})
            r.raise_for_status()
            lines = []
            for s in r.json()["stops"]:
                lines.append(f"{s['id']}: {s['name']} ({s['area']})")
            return [types.TextContent(type="text", text="\n".join(lines) or "No stops found.")]
        elif name == "departures":
            stop = quote(args["stop_id"], safe="")
            limit = max(1, min(args.get("limit", 5), 20))
            r = await client.get(f"{BASE_URL}/stops/{stop}/departures", params={"limit": limit})
            r.raise_for_status()
            lines = []
            for d in r.json()["departures"]:
                delay = f" (+{d['delay']} min)" if d.get("delay") else ""
                lines.append(f"{d['time']}{delay} {d['line']} to {d['headsign']}, pier {d['pier']}")
            return [types.TextContent(type="text", text="\n".join(lines) or "No more departures today.")]
        elif name == "line_status":
            line = quote(args["line"].upper(), safe="")
            r = await client.get(f"{BASE_URL}/lines/{line}/status")
            if r.status_code == 404:
                return [types.TextContent(type="text", text=f"There is no line {args['line']}.")]
            r.raise_for_status()
            data = r.json()
            return [types.TextContent(type="text", text=f"{data['line']}: {data['status']}. {data.get('note', '')}")]
        elif name == "plan_trip":
            params = {"from": args["origin"], "to": args["destination"]}
            if args.get("depart_at"):
                params["at"] = args["depart_at"]
            r = await client.get(f"{BASE_URL}/trips", params=params)
            r.raise_for_status()
            trips = r.json()["trips"]
            if not trips:
                return [types.TextContent(type="text", text="No connection found.")]
            text = "\n\n".join(
                f"{t['depart']} - {t['arrive']}: " + ", then ".join(f"{leg['line']} from pier {leg['pier']}" for leg in t["legs"])
                for t in trips[:3]
            )
            return [types.TextContent(type="text", text=text)]
        elif name == "service_alerts":
            r = await client.get(f"{BASE_URL}/alerts")
            r.raise_for_status()
            alerts = r.json()["alerts"]
            text = "\n".join(f"[{a['line']}] {a['text']}" for a in alerts)
            return [types.TextContent(type="text", text=text or "No alerts.")]
        else:
            raise ValueError(f"Unknown tool: {name}")


async def main():
    async with mcp.server.stdio.stdio_server() as (read_stream, write_stream):
        await server.run(
            read_stream,
            write_stream,
            InitializationOptions(
                server_name="harbour-lines",
                server_version="0.3.0",
                capabilities=server.get_capabilities(NotificationOptions(), {}),
            ),
        )


if __name__ == "__main__":
    asyncio.run(main())
