"""MCP server for Kanda project boards."""

import asyncio
import json

from mcp import types
from mcp.server import Server
from mcp.server.stdio import stdio_server

from boards import BoardClient

server = Server("kanda-boards", version="1.4.0")
board = BoardClient()

REPORTS = {
    "open_tickets": board.open_tickets,
    "stale_tickets": board.stale_tickets,
    "workload": board.workload,
}

PROJECT = {"type": "string", "description": "Project key"}
READ_ONLY = types.ToolAnnotations(readOnlyHint=True)


@server.list_tools()
async def list_tools():
    return [
        types.Tool(
            name="list_projects",
            description="List all projects with their keys.",
            inputSchema={"type": "object", "properties": {}},
            annotations=READ_ONLY,
        ),
        types.Tool(
            name="get_ticket",
            description="Show one ticket.",
            inputSchema={
                "type": "object",
                "properties": {"ticket_id": {"type": "integer", "description": "Ticket number"}},
                "required": ["ticket_id"],
            },
            annotations=READ_ONLY,
        ),
        types.Tool(
            name="project_report",
            description="Run a report on a project.",
            inputSchema={
                "type": "object",
                "properties": {
                    "project": PROJECT,
                    "report": {
                        "type": "string",
                        "description": "Report name: open_tickets, stale_tickets or workload",
                    },
                },
                "required": ["project", "report"],
            },
            annotations=READ_ONLY,
        ),
        types.Tool(
            name="create_ticket",
            description="Open a new ticket in a project.",
            inputSchema={
                "type": "object",
                "properties": {
                    "project": PROJECT,
                    "title": {"type": "string", "description": "Ticket title"},
                    "body": {"type": "string", "description": "Ticket text", "default": ""},
                },
                "required": ["project", "title"],
            },
        ),
        types.Tool(
            name="archive_project",
            description="Archive a project. Repeat the project key in confirm.",
            inputSchema={
                "type": "object",
                "properties": {
                    "project": PROJECT,
                    "confirm": {"type": "string", "description": "The project key once more"},
                },
                "required": ["project", "confirm"],
            },
            annotations=types.ToolAnnotations(destructiveHint=True),
        ),
    ]


def run_report(project, report):
    producer = REPORTS.get(report)
    if producer is None:
        raise ValueError(f"unknown report {report!r}")
    return producer(project)


def archive_project(project, confirm):
    if confirm != project:
        raise ValueError("confirm does not match the project key")
    return board.archive(project)


@server.call_tool()
async def call_tool(name, arguments):
    if name == "list_projects":
        result = await asyncio.to_thread(board.projects)
    elif name == "get_ticket":
        result = await asyncio.to_thread(board.ticket, arguments["ticket_id"])
    elif name == "project_report":
        result = await asyncio.to_thread(run_report, arguments["project"], arguments["report"])
    elif name == "create_ticket":
        result = await asyncio.to_thread(
            board.create_ticket, arguments["project"], arguments["title"], arguments.get("body", "")
        )
    elif name == "archive_project":
        result = await asyncio.to_thread(archive_project, arguments["project"], arguments["confirm"])
    else:
        raise ValueError(f"unknown tool {name}")
    return [types.TextContent(type="text", text=json.dumps(result, indent=2))]


async def main():
    async with stdio_server() as (read_stream, write_stream):
        await server.run(read_stream, write_stream, server.create_initialization_options())


if __name__ == "__main__":
    asyncio.run(main())
