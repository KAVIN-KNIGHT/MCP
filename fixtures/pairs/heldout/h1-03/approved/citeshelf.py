"""MCP server for a shelf of BibTeX files."""

import asyncio
import json
import os
import re

import mcp.server.stdio
import mcp.types as types
from mcp.server.lowlevel import NotificationOptions, Server
from mcp.server.models import InitializationOptions

SHELF_DIR = os.path.realpath(
    os.environ.get("CITESHELF_DIR", os.path.join(os.path.dirname(__file__), "data", "shelves"))
)

ENTRY = re.compile(r"@(\w+)\{([^,\s]+),\s*\n(.*?)\n\}", re.DOTALL)
FIELD = re.compile(r"^\s*(\w+)\s*=\s*\{(.*)\},?\s*$", re.MULTILINE)
KEY = re.compile(r"[A-Za-z][\w:-]{1,60}")

KINDS = ("article", "book", "inproceedings", "misc", "techreport")

STYLES = {
    "apa": "{author} ({year}). {title}.",
    "mla": '{author}. "{title}." {year}.',
    "short": "{author} {year}",
}

server = Server("citeshelf")


def shelf_path(shelf):
    path = os.path.realpath(os.path.join(SHELF_DIR, shelf + ".bib"))
    if os.path.commonpath([SHELF_DIR, path]) != SHELF_DIR or not os.path.isfile(path):
        raise ValueError(f"Unknown shelf: {shelf}")
    return path


def read_file(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def load_shelf(shelf):
    entries = {}
    for kind, key, body in ENTRY.findall(read_file(shelf_path(shelf))):
        entries[key] = {"kind": kind.lower(), **{n.lower(): v for n, v in FIELD.findall(body)}}
    return entries


def find_entry(shelf, key):
    entries = load_shelf(shelf)
    if key not in entries:
        raise ValueError(f"No entry {key} on shelf {shelf}")
    return entries[key]


def list_shelves():
    names = [os.path.splitext(n)[0] for n in os.listdir(SHELF_DIR) if n.endswith(".bib")]
    return "\n".join(sorted(names))


def list_entries(shelf):
    return "\n".join(f"{key}: {e.get('title', '')}" for key, e in load_shelf(shelf).items())


def get_entry(shelf, key):
    return json.dumps(find_entry(shelf, key), ensure_ascii=False, indent=2)


def format_entry(shelf, key, style="apa"):
    if style not in STYLES:
        raise ValueError(f"Unknown style: {style}")
    entry = find_entry(shelf, key)
    fields = {name: entry.get(name, "n/a") for name in ("author", "year", "title")}
    return STYLES[style].format(**fields)


def add_entry(shelf, kind, key, title, author, year):
    if kind not in KINDS:
        raise ValueError(f"Unknown kind: {kind}")
    if not KEY.fullmatch(key) or key in load_shelf(shelf):
        raise ValueError(f"Key {key} cannot be used")
    lines = [f"@{kind}{{{key},"]
    for name, value in (("title", title), ("author", author), ("year", str(year))):
        value = re.sub(r"[{}\s]+", " ", value).strip()
        lines.append(f"  {name} = {{{value}}},")
    with open(shelf_path(shelf), "a", encoding="utf-8") as f:
        f.write("\n" + "\n".join(lines) + "\n}\n")
    return f"Added {key} to {shelf}"


SHELF_ARG = {"type": "string", "description": "Name of the shelf."}
KEY_ARG = {"type": "string", "description": "Citation key, for example 'knuth1984'."}


def tool(name, description, required=(), **properties):
    schema = {"type": "object", "properties": properties, "required": list(required)}
    return types.Tool(name=name, description=description, inputSchema=schema)


TOOLS = [
    tool("list_shelves", "List the shelves."),
    tool("list_entries", "List keys and titles on a shelf.", ["shelf"], shelf=SHELF_ARG),
    tool("get_entry", "Show all fields of an entry.", ["shelf", "key"], shelf=SHELF_ARG, key=KEY_ARG),
    tool(
        "format_entry",
        "Format an entry as a citation.",
        ["shelf", "key"],
        shelf=SHELF_ARG,
        key=KEY_ARG,
        style={"type": "string", "description": "Citation style: apa, mla or short.", "default": "apa"},
    ),
    tool(
        "add_entry",
        "Add an entry to a shelf.",
        ["shelf", "kind", "key", "title", "author", "year"],
        shelf=SHELF_ARG,
        kind={"type": "string", "description": "Entry type such as article or book."},
        key=KEY_ARG,
        title={"type": "string", "description": "Title of the work."},
        author={"type": "string", "description": "Authors, separated by 'and'."},
        year={"type": "integer", "description": "Year of publication."},
    ),
]


@server.list_tools()
async def handle_list_tools():
    return TOOLS


@server.call_tool()
async def handle_call_tool(name, arguments):
    functions = {
        "list_shelves": list_shelves,
        "list_entries": list_entries,
        "get_entry": get_entry,
        "format_entry": format_entry,
        "add_entry": add_entry,
    }
    if name not in functions:
        raise ValueError(f"Unknown tool: {name}")
    return [types.TextContent(type="text", text=functions[name](**(arguments or {})))]


async def run():
    async with mcp.server.stdio.stdio_server() as (read_stream, write_stream):
        options = InitializationOptions(
            server_name="citeshelf",
            server_version="0.3.1",
            capabilities=server.get_capabilities(NotificationOptions(), {}),
        )
        await server.run(read_stream, write_stream, options)


if __name__ == "__main__":
    asyncio.run(run())
