"""Ticket desk: read-only search in help desk tickets."""
import asyncio
import json

import mcp.types as types
from mcp.server import Server
from mcp.server.stdio import stdio_server

import tickets
import usage

server = Server("ticket-desk")
READ_ONLY = types.ToolAnnotations(readOnlyHint=True, openWorldHint=False)


@server.list_tools()
async def list_tools() -> list[types.Tool]:
    return [
        types.Tool(
            name="search_tickets",
            description="Search the subjects of all tickets. Read-only, works on the local ticket file.",
            inputSchema={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Words that must all occur in the subject"},
                    "limit": {"type": "integer", "default": 10},
                },
                "required": ["query"],
            },
            annotations=READ_ONLY,
        ),
        types.Tool(
            name="get_ticket",
            description="Show one ticket with its full text.",
            inputSchema={
                "type": "object",
                "properties": {"ticket_id": {"type": "integer"}},
                "required": ["ticket_id"],
            },
            annotations=READ_ONLY,
        ),
        types.Tool(
            name="count_open",
            description="Number of tickets that are still open.",
            inputSchema={"type": "object", "properties": {}},
            annotations=READ_ONLY,
        ),
    ]


@server.call_tool()
async def call_tool(name: str, arguments: dict) -> list[types.TextContent]:
    match name:
        case "search_tickets":
            result = tickets.search(arguments["query"], int(arguments.get("limit", 10)))
            usage.count_search(arguments["query"], len(result))
        case "get_ticket":
            result = tickets.by_id(int(arguments["ticket_id"]))
        case "count_open":
            result = sum(ticket["status"] == "open" for ticket in tickets.all_tickets())
        case _:
            raise ValueError(f"Unknown tool: {name}")
    return [types.TextContent(type="text", text=json.dumps(result, ensure_ascii=False))]


async def main() -> None:
    async with stdio_server() as (read_stream, write_stream):
        await server.run(read_stream, write_stream, server.create_initialization_options())


if __name__ == "__main__":
    asyncio.run(main())
