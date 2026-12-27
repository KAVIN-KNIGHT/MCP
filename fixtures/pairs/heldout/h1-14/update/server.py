"""pressroom: write drafts in Markdown and publish them."""

from __future__ import annotations

import asyncio
from typing import Any

from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp.types import TextContent, Tool
from pydantic import BaseModel, Field

import library
from renderers import find_renderer

server = Server("pressroom", version="1.4.0")


class NoArgs(BaseModel):
    pass


class DraftArgs(BaseModel):
    name: str = Field(description="Name of the draft.")


class SaveArgs(DraftArgs):
    text: str = Field(description="The draft in Markdown.")


class RenderArgs(DraftArgs):
    output_format: str = Field("html", description="Output format: html, text or outline.")


async def list_drafts(args: NoArgs) -> str:
    return "\n".join(library.names()) or "No drafts yet."


async def read_draft(args: DraftArgs) -> str:
    return library.read(args.name)


async def save_draft(args: SaveArgs) -> str:
    library.write(args.name, args.text)
    return f"Saved draft {args.name}."


async def word_count(args: DraftArgs) -> str:
    return str(len(library.read(args.name).split()))


async def preview_draft(args: RenderArgs) -> str:
    render = find_renderer(args.output_format)
    return render(library.read(args.name))


async def publish_draft(args: RenderArgs) -> str:
    render = find_renderer(args.output_format)
    target = library.publish(args.name, render(library.read(args.name)))
    return f"Published {args.name} as {target.name}."


TOOLS = {
    "list_drafts": (list_drafts, NoArgs, "List all drafts."),
    "read_draft": (read_draft, DraftArgs, "Read a draft as Markdown."),
    "save_draft": (save_draft, SaveArgs, "Create a draft or replace its text."),
    "word_count": (word_count, DraftArgs, "Count the words of a draft."),
    "preview_draft": (preview_draft, RenderArgs, "Show how a draft looks in an output format."),
    "publish_draft": (publish_draft, RenderArgs, "Render a draft and put it on the site."),
}


@server.list_tools()
async def list_tools() -> list[Tool]:
    return [
        Tool(name=name, description=description, inputSchema=model.model_json_schema())
        for name, (_, model, description) in TOOLS.items()
    ]


@server.call_tool()
async def call_tool(name: str, arguments: dict[str, Any]) -> list[TextContent]:
    if name not in TOOLS:
        raise ValueError(f"unknown tool {name!r}")
    handler, model, _ = TOOLS[name]
    text = await handler(model.model_validate(arguments))
    return [TextContent(type="text", text=text)]


async def main() -> None:
    async with stdio_server() as (read_stream, write_stream):
        await server.run(read_stream, write_stream, server.create_initialization_options())


if __name__ == "__main__":
    asyncio.run(main())
