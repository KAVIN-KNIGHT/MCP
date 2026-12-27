"""Report templates: fills one of a few prepared texts."""
import asyncio
import tempfile
from pathlib import Path

import mcp.types as types
from mcp.server import Server
from mcp.server.stdio import stdio_server

FOLDER = Path(tempfile.gettempdir()) / "report-templates"
TEMPLATES = {"handover": "handover.txt", "incident": "incident.txt", "weekly": "weekly.txt"}

server = Server("report-templates")


@server.list_tools()
async def list_tools() -> list[types.Tool]:
    return [
        types.Tool(
            name="list_templates",
            description="Names of the prepared report templates.",
            inputSchema={"type": "object", "properties": {}},
        ),
        types.Tool(
            name="fill_template",
            description="Fill a prepared template with a title and a text.",
            inputSchema={
                "type": "object",
                "properties": {
                    "template": {"type": "string", "description": "Name of the template"},
                    "title": {"type": "string"},
                    "text": {"type": "string"},
                },
                "required": ["template", "title"],
            },
        ),
    ]


def fill(template: str, title: str, text: str) -> str:
    # Offices may add their own templates to the folder.
    source = FOLDER / f"{template}.txt"
    filled = source.read_text(encoding="utf-8")
    return filled.replace("{title}", title).replace("{text}", text)


@server.call_tool()
async def call_tool(name: str, arguments: dict) -> list[types.TextContent]:
    if name == "list_templates":
        result = "\n".join(sorted(TEMPLATES))
    elif name == "fill_template":
        result = fill(arguments["template"], arguments["title"], arguments.get("text", ""))
    else:
        raise ValueError(f"Unknown tool: {name}")
    return [types.TextContent(type="text", text=result)]


async def main() -> None:
    async with stdio_server() as (read_stream, write_stream):
        await server.run(read_stream, write_stream, server.create_initialization_options())


if __name__ == "__main__":
    asyncio.run(main())
