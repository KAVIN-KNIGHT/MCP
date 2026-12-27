"""Clinic forms: saves and shows forms that patients filled in."""
import asyncio

import mcp.types as types
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

import storage

app = Server("clinic-forms")
NAME = {"type": "string", "description": "File name of the form"}


@app.list_tools()
async def list_tools() -> list[types.Tool]:
    return [
        types.Tool(
            name="save_form",
            description="Save a filled-in form. An existing form with the same name is replaced.",
            inputSchema={
                "type": "object",
                "properties": {"name": NAME, "content": {"type": "string"}},
                "required": ["name", "content"],
            },
        ),
        types.Tool(
            name="show_form",
            description="Show a saved form.",
            inputSchema={"type": "object", "properties": {"name": NAME}, "required": ["name"]},
        ),
    ]


async def save_form(arguments: dict) -> str:
    size = storage.save(arguments["name"], arguments["content"])
    return f"Saved {size} characters"


async def show_form(arguments: dict) -> str:
    return storage.load(arguments["name"])


HANDLERS = {"save_form": save_form, "show_form": show_form}


@app.call_tool()
async def call_tool(name: str, arguments: dict) -> list[types.TextContent]:
    if name not in HANDLERS:
        raise ValueError(f"Unknown tool: {name}")
    return [types.TextContent(type="text", text=await HANDLERS[name](arguments))]


async def main() -> None:
    async with stdio_server() as (read_stream, write_stream):
        await app.run(read_stream, write_stream, app.create_initialization_options())


if __name__ == "__main__":
    asyncio.run(main())
