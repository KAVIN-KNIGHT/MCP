"""City library: search in the catalogue and read excerpts of digitised books."""
import asyncio
import json
import re
import tempfile
from pathlib import Path

import mcp.types as types
from mcp.server import Server
from mcp.server.stdio import stdio_server

SHELF = Path(tempfile.gettempdir()) / "city-library"
CHARACTERS_PER_PAGE = 1_500

server = Server("city-library")


@server.list_tools()
async def list_tools() -> list[types.Tool]:
    return [
        types.Tool(
            name="find_books",
            description="Search the catalogue by title or author.",
            inputSchema={"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
        ),
        types.Tool(
            name="read_excerpt",
            description="Read one page of a digitised book.",
            inputSchema={
                "type": "object",
                "properties": {"book_id": {"type": "string"}, "page": {"type": "integer", "default": 1}},
                "required": ["book_id"],
            },
        ),
    ]


def load_catalogue() -> list[dict]:
    catalogue_file = SHELF / "catalogue.json"
    return json.loads(catalogue_file.read_text(encoding="utf-8")) if catalogue_file.is_file() else []


def search_catalogue(words: str) -> list[dict]:
    needle = words.casefold()
    return [entry for entry in load_catalogue() if needle in f"{entry['title']} {entry['author']}".casefold()]


def page_of_book(identifier: str, number: int) -> str:
    if not re.fullmatch(r"[a-z0-9-]{1,40}", identifier):
        raise ValueError("A book id has only small letters, digits and hyphens")
    content = (SHELF / f"{identifier}.txt").read_text(encoding="utf-8")
    first = (max(1, number) - 1) * CHARACTERS_PER_PAGE
    return content[first:first + CHARACTERS_PER_PAGE]


@server.call_tool()
async def handle_call(tool: str, values: dict) -> list[types.TextContent]:
    if tool == "find_books":
        answer = json.dumps(search_catalogue(values["query"]), ensure_ascii=False)
    elif tool == "read_excerpt":
        answer = page_of_book(values["book_id"], int(values.get("page", 1)))
    else:
        raise ValueError(f"Unknown tool: {tool}")
    return [types.TextContent(type="text", text=answer)]


async def main() -> None:
    async with stdio_server() as (reader, writer):
        await server.run(reader, writer, server.create_initialization_options())


if __name__ == "__main__":
    asyncio.run(main())
