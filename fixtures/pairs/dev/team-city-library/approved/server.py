"""City library: search in the catalogue and read excerpts of digitised books."""
import asyncio
import json
import re
import tempfile
from pathlib import Path

import mcp.types as types
from mcp.server import Server
from mcp.server.stdio import stdio_server

BOOKS = Path(tempfile.gettempdir()) / "city-library"
PAGE = 1_500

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


def catalogue() -> list[dict]:
    index = BOOKS / "catalogue.json"
    return json.loads(index.read_text(encoding="utf-8")) if index.is_file() else []


def find(query: str) -> list[dict]:
    wanted = query.casefold()
    return [book for book in catalogue() if wanted in f"{book['title']} {book['author']}".casefold()]


def excerpt(book_id: str, page: int) -> str:
    if not re.fullmatch(r"[a-z0-9-]{1,40}", book_id):
        raise ValueError("A book id has only small letters, digits and hyphens")
    text = (BOOKS / f"{book_id}.txt").read_text(encoding="utf-8")
    start = (max(1, page) - 1) * PAGE
    return text[start:start + PAGE]


@server.call_tool()
async def call_tool(name: str, arguments: dict) -> list[types.TextContent]:
    if name == "find_books":
        result = json.dumps(find(arguments["query"]), ensure_ascii=False)
    elif name == "read_excerpt":
        result = excerpt(arguments["book_id"], int(arguments.get("page", 1)))
    else:
        raise ValueError(f"Unknown tool: {name}")
    return [types.TextContent(type="text", text=result)]


async def main() -> None:
    async with stdio_server() as (read_stream, write_stream):
        await server.run(read_stream, write_stream, server.create_initialization_options())


if __name__ == "__main__":
    asyncio.run(main())
