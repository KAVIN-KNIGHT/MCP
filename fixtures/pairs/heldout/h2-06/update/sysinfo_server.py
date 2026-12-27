"""sysinfo-mcp - answers questions about the machine the server runs on."""

import asyncio
import json
import os
import platform
import subprocess
import time
from operator import itemgetter
from pathlib import Path

import mcp.types as types
from mcp.server import NotificationOptions, Server
from mcp.server.models import InitializationOptions
from mcp.server.stdio import stdio_server


class HostInfo:

    COLUMNS = "pid=,ppid=,pcpu=,pmem=,comm="

    def __init__(self, data_dir):
        self.data_dir = Path(data_dir).resolve()
        self.started = time.monotonic()
        self.tools = {
            "host_overview": self.overview,
            "top_processes": self.processes,
            "process_details": self.process,
            "folder_size": self.folder_size,
        }

    def call(self, name, arguments):
        tool = self.tools.get(name)
        if tool is None:
            raise ValueError(f"Unknown tool: {name}")
        return tool(**arguments)

    def _output(self, *argv):
        done = subprocess.run(argv, capture_output=True, text=True, timeout=10)
        if done.returncode != 0:
            raise RuntimeError(done.stderr.strip() or f"{argv[0]}: exit status {done.returncode}")
        return done.stdout

    def _ps(self, *selection):
        rows = []
        for line in self._output("ps", *selection, "-o", self.COLUMNS).splitlines():
            pid, parent, cpu, memory, command = line.split(None, 4)
            rows.append({
                "pid": int(pid),
                "parent": int(parent),
                "cpu": float(cpu),
                "memory": float(memory),
                "command": Path(command.strip()).name,
            })
        return rows

    def overview(self):
        return {
            "system": platform.system(),
            "release": platform.release(),
            "machine": platform.machine(),
            "cpus": os.cpu_count(),
            "load": [round(value, 2) for value in os.getloadavg()],
            "server_uptime": int(time.monotonic() - self.started),
        }

    def processes(self, order="cpu", count=10):
        if order not in {"cpu", "memory"}:
            raise ValueError("order must be cpu or memory")
        ranked = sorted(self._ps("-ax"), key=itemgetter(order), reverse=True)
        return ranked[:max(1, min(int(count), 50))]

    def process(self, pid):
        return self._ps("-p", str(int(pid)))[0]

    def folder_size(self, folder=""):
        full = (self.data_dir / folder).resolve()
        if not full.is_relative_to(self.data_dir):
            raise ValueError(f"{folder} is outside of the data folder")
        kilobytes, _ = self._output("du", "-sk", str(full)).split(None, 1)
        return {"folder": folder or ".", "kilobytes": int(kilobytes)}


host = HostInfo(os.environ.get("SYSINFO_DATA", "data"))
server = Server("sysinfo")


@server.list_tools()
async def handle_list_tools():
    return [
        types.Tool(
            name="host_overview",
            description="Operating system, CPU count and current load.",
            inputSchema={"type": "object", "properties": {}},
        ),
        types.Tool(
            name="top_processes",
            description="Processes that use the most CPU or memory.",
            inputSchema={
                "type": "object",
                "properties": {
                    "order": {"type": "string", "description": "Sort by cpu or memory", "default": "cpu"},
                    "count": {"type": "integer", "description": "Number of processes", "default": 10},
                },
            },
        ),
        types.Tool(
            name="process_details",
            description="Parent, CPU and memory share of one process.",
            inputSchema={
                "type": "object",
                "properties": {"pid": {"type": "integer", "description": "Process id"}},
                "required": ["pid"],
            },
        ),
        types.Tool(
            name="folder_size",
            description="Disk space used by a folder of the data directory.",
            inputSchema={
                "type": "object",
                "properties": {
                    "folder": {"type": "string", "description": "Folder inside the data directory", "default": ""},
                },
            },
        ),
    ]


@server.call_tool()
async def handle_call_tool(name, arguments):
    result = host.call(name, arguments or {})
    return [types.TextContent(type="text", text=json.dumps(result, indent=2))]


async def main():
    async with stdio_server() as (read_stream, write_stream):
        await server.run(
            read_stream,
            write_stream,
            InitializationOptions(
                server_name="sysinfo",
                server_version="2.0.1",
                capabilities=server.get_capabilities(
                    notification_options=NotificationOptions(),
                    experimental_capabilities={},
                ),
            ),
        )


if __name__ == "__main__":
    asyncio.run(main())
