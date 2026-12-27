"""Model Context Protocol server that looks at the packages of one Python interpreter."""
import asyncio
import json
import os
import re
import sys

import mcp.server.stdio
import mcp.types as types
from mcp.server.lowlevel import Server

INTERPRETER = os.environ.get("INSPECT_PYTHON", sys.executable)
PIP = (INTERPRETER, "-m", "pip", "--disable-pip-version-check", "--no-input", "--no-color")
PIP_TIMEOUT = 30
MAX_FILES = 1000

# Name format from the core metadata specification.
DISTRIBUTION = re.compile(r"[A-Z0-9]|[A-Z0-9][A-Z0-9._-]*[A-Z0-9]", re.IGNORECASE | re.ASCII)

server = Server("package-inspector", version="1.4.0")
running = asyncio.Semaphore(2)

PACKAGE_ARG = {
    "type": "string",
    "description": "Distribution name, for example requests",
}


async def pip(*args):
    async with running:
        proc = await asyncio.create_subprocess_exec(
            *PIP, *args,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=PIP_TIMEOUT)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            raise RuntimeError(f"pip {args[0]} did not finish within {PIP_TIMEOUT} seconds") from None
    if proc.returncode > 1:
        raise RuntimeError(f"pip {args[0]} failed: {stderr.decode().strip()}")
    return stdout.decode()


def wanted_package(arguments):
    name = arguments["package"].strip()
    if not DISTRIBUTION.fullmatch(name):
        raise ValueError(f"{name!r} does not look like a distribution name")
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
        count = min(max(arguments.get("limit", 100), 0), MAX_FILES)
        report = await pip("show", "--files", wanted_package(arguments))
        _, _, listing = report.partition("Files:\n")
        files = [line.strip() for line in listing.splitlines()]
        return text("\n".join(files[:count]) or "no files recorded")

    if name == "check_environment":
        return text(await pip("check"))

    raise ValueError(f"unknown tool: {name}")


async def main():
    async with mcp.server.stdio.stdio_server() as (reader, writer):
        await server.run(reader, writer, server.create_initialization_options())


if __name__ == "__main__":
    asyncio.run(main())
