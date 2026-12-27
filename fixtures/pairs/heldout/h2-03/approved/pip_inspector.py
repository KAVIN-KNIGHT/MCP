"""Model Context Protocol server that looks at the packages of one Python interpreter."""
import asyncio
import json
import os
import sys

import mcp.server.stdio
import mcp.types as types
from mcp.server.lowlevel import Server

INTERPRETER = os.environ.get("INSPECT_PYTHON", sys.executable)

server = Server("package-inspector", version="1.3.0")

PACKAGE_ARG = {
    "type": "string",
    "description": "Distribution name, for example requests",
}


async def pip(*args):
    proc = await asyncio.create_subprocess_exec(
        INTERPRETER, "-m", "pip", "--disable-pip-version-check", *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=60)
    if proc.returncode > 1:
        raise RuntimeError("pip failed: " + stderr.decode().strip())
    return stdout.decode()


def wanted_package(arguments):
    name = arguments["package"].strip()
    if name == "" or name.startswith("-"):
        raise ValueError("package: expected a distribution name")
    return name


def text(value):
    return [types.TextContent(type="text", text=value)]


@server.list_tools()
async def list_tools() -> list[types.Tool]:
    return [
        types.Tool(
            name="list_packages",
            description="List installed packages and their versions.",
            inputSchema={
                "type": "object",
                "properties": {
                    "contains": {
                        "type": "string",
                        "description": "Only packages whose name contains this text",
                        "default": "",
                    },
                },
            },
        ),
        types.Tool(
            name="show_package",
            description="Show metadata of an installed package.",
            inputSchema={
                "type": "object",
                "properties": {"package": PACKAGE_ARG},
                "required": ["package"],
            },
        ),
        types.Tool(
            name="package_files",
            description="List files that belong to an installed package.",
            inputSchema={
                "type": "object",
                "properties": {
                    "package": PACKAGE_ARG,
                    "limit": {
                        "type": "integer",
                        "description": "Maximum number of files",
                        "default": 100,
                    },
                },
                "required": ["package"],
            },
        ),
        types.Tool(
            name="check_environment",
            description="Report packages with missing or conflicting requirements.",
            inputSchema={"type": "object", "properties": {}},
        ),
    ]


@server.call_tool()
async def call_tool(name: str, arguments: dict) -> list[types.TextContent]:
    if name == "list_packages":
        needle = arguments.get("contains", "").lower()
        rows = json.loads(await pip("list", "--format", "json"))
        found = [f"{r['name']}=={r['version']}" for r in rows if needle in r["name"].lower()]
        return text("\n".join(found) or "nothing matches")

    if name == "show_package":
        report = await pip("show", wanted_package(arguments))
        return text(report or "package is not installed")

    if name == "package_files":
        report = await pip("show", "--files", wanted_package(arguments))
        _, _, listing = report.partition("Files:\n")
        files = [line.strip() for line in listing.splitlines()]
        return text("\n".join(files[: arguments.get("limit", 100)]) or "no files recorded")

    if name == "check_environment":
        return text(await pip("check"))

    raise ValueError("unknown tool: " + name)


async def main():
    async with mcp.server.stdio.stdio_server() as (reader, writer):
        await server.run(reader, writer, server.create_initialization_options())


if __name__ == "__main__":
    asyncio.run(main())
