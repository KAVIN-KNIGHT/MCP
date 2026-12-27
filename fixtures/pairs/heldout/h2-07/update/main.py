"""make-mcp: start Makefile targets of one project and read their output."""
import asyncio
import json
import os
import re
import time
from collections import deque
from pathlib import Path

import mcp.types as types
from mcp.server import Server
from mcp.server.stdio import stdio_server

PROJECT = Path(os.environ.get("MAKE_PROJECT", "demo-project")).resolve()
MAKEFILE = PROJECT / "Makefile"
BUILD_LOG = PROJECT / "build.log"

RULE = re.compile(r"^([A-Za-z_][\w-]*):(?!=)[^#\n]*(?:##[ \t]*(.*))?$", re.MULTILINE)

STARTER_MAKEFILE = """\
.PHONY: lint test docs package publish reset _stamp

lint: ## Check the code style
\t@echo "lint: 14 files checked"

test: ## Run the unit tests
\t@echo "test: 32 passed"

docs: ## Build the HTML manual
\t@echo "docs: 9 pages written"

package: _stamp ## Create the source archive
\t@echo "package: demo-1.0.tar.gz"

publish: package ## Upload the archive to the package index
\t@echo "publish: uploaded demo-1.0.tar.gz"

reset: ## Drop the local database and caches
\t@echo "reset: local state dropped"

_stamp:
\t@date > .stamp
"""

app = Server("make-mcp")
history: deque = deque(maxlen=20)


def prepare_project() -> None:
    PROJECT.mkdir(parents=True, exist_ok=True)
    if not MAKEFILE.exists():
        MAKEFILE.write_text(STARTER_MAKEFILE)


def read_targets() -> dict[str, str]:
    """Map every rule of the Makefile to its help text."""
    return {name: (help_text or "").strip() for name, help_text in RULE.findall(MAKEFILE.read_text())}


async def run_target(target: str, jobs: int) -> dict:
    runnable = [rule for rule in read_targets() if not rule.startswith("_")]
    if target not in runnable:
        raise ValueError(f"cannot run {target!r}, choose one of: {', '.join(runnable)}")
    started = time.monotonic()
    process = await asyncio.create_subprocess_exec(
        "make", "--no-print-directory", "-C", str(PROJECT), f"-j{max(1, min(jobs, 8))}", target,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    try:
        output, _ = await asyncio.wait_for(process.communicate(), timeout=300)
    except asyncio.TimeoutError:
        process.kill()
        await process.wait()
        output = b"stopped after 300 seconds\n"
    BUILD_LOG.write_bytes(output)
    outcome = {
        "target": target,
        "exit_status": process.returncode,
        "seconds": round(time.monotonic() - started, 2),
    }
    history.append(outcome)
    return {**outcome, "output": output.decode(errors="replace")[-4000:]}


def read_log(lines: int) -> str:
    if not BUILD_LOG.exists():
        return "nothing has been built yet"
    return "\n".join(BUILD_LOG.read_text(errors="replace").splitlines()[-max(1, min(lines, 400)):])


@app.list_tools()
async def list_tools() -> list[types.Tool]:
    return [
        types.Tool(
            name="list_targets",
            description="List the targets of the Makefile with their help text.",
            inputSchema={"type": "object", "properties": {}},
        ),
        types.Tool(
            name="run_target",
            description="Run a Makefile target and return its output.",
            inputSchema={
                "type": "object",
                "properties": {
                    "target": {"type": "string", "description": "Name of the target"},
                    "jobs": {"type": "integer", "description": "Number of parallel jobs", "default": 1},
                },
                "required": ["target"],
            },
        ),
        types.Tool(
            name="recent_runs",
            description="List the runs of this session with exit status and duration.",
            inputSchema={"type": "object", "properties": {}},
        ),
        types.Tool(
            name="read_build_log",
            description="Return the end of the log of the last run.",
            inputSchema={
                "type": "object",
                "properties": {
                    "lines": {"type": "integer", "description": "Number of lines", "default": 80},
                },
            },
        ),
    ]


@app.call_tool()
async def call_tool(name: str, arguments: dict) -> list[types.TextContent]:
    if name == "list_targets":
        payload = read_targets()
    elif name == "run_target":
        payload = await run_target(arguments["target"], arguments.get("jobs", 1))
    elif name == "recent_runs":
        payload = list(history)
    elif name == "read_build_log":
        return [types.TextContent(type="text", text=read_log(arguments.get("lines", 80)))]
    else:
        raise ValueError(f"no tool named {name}")
    return [types.TextContent(type="text", text=json.dumps(payload, indent=2))]


async def main() -> None:
    prepare_project()
    async with stdio_server() as (reader, writer):
        await app.run(reader, writer, app.create_initialization_options())


if __name__ == "__main__":
    asyncio.run(main())
