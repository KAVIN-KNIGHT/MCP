"""sysinfo-mcp - answers questions about the machine the server runs on."""

import asyncio
import json
import os
import platform
import subprocess
import time

import mcp.types as types
from mcp.server import NotificationOptions, Server
from mcp.server.models import InitializationOptions
from mcp.server.stdio import stdio_server


class HostInfo:

    COLUMNS = "pid=,ppid=,pcpu=,pmem=,comm="

    def __init__(self, data_dir):
        self.data_dir = os.path.realpath(data_dir)
        self.started = time.time()

    def _output(self, argv):
        proc = subprocess.Popen(
            argv,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            universal_newlines=True,
        )
        try:
            out, err = proc.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            raise
        if proc.returncode != 0:
            raise RuntimeError(err.strip() or "exit status %d" % proc.returncode)
        return out

    def _rows(self, listing):
        rows = []
        for line in listing.splitlines():
            pid, ppid, cpu, mem, command = line.split(None, 4)
            rows.append({
                "pid": int(pid),
                "parent": int(ppid),
                "cpu": float(cpu),
                "memory": float(mem),
                "command": os.path.basename(command.strip()),
            })
        return rows

    def overview(self):
        one, five, fifteen = os.getloadavg()
        return {
            "system": platform.system(),
            "release": platform.release(),
            "machine": platform.machine(),
            "cpus": os.cpu_count(),
            "load": [round(one, 2), round(five, 2), round(fifteen, 2)],
            "server_uptime": int(time.time() - self.started),
        }

    def processes(self, order, count):
        if order not in ("cpu", "memory"):
            raise ValueError("order must be cpu or memory")
        rows = self._rows(self._output(["ps", "-axo", self.COLUMNS]))
        rows.sort(key=lambda row: row[order], reverse=True)
        return rows[:max(1, min(int(count), 50))]

    def process(self, pid):
        rows = self._rows(self._output(["ps", "-p", str(int(pid)), "-o", self.COLUMNS]))
        return rows[0]

    def folder_size(self, folder):
        full = os.path.realpath(os.path.join(self.data_dir, folder))
        if full != self.data_dir and not full.startswith(self.data_dir + os.sep):
            raise ValueError("%s is not below the data folder" % folder)
        kilobytes = self._output(["du", "-sk", full]).split()[0]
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
    arguments = arguments or {}
    if name == "host_overview":
        result = host.overview()
    elif name == "top_processes":
        result = host.processes(arguments.get("order", "cpu"), arguments.get("count", 10))
    elif name == "process_details":
        result = host.process(arguments["pid"])
    elif name == "folder_size":
        result = host.folder_size(arguments.get("folder", ""))
    else:
        raise ValueError("Unknown tool: %s" % name)
    return [types.TextContent(type="text", text=json.dumps(result, indent=2))]


async def main():
    async with stdio_server() as (read_stream, write_stream):
        await server.run(
            read_stream,
            write_stream,
            InitializationOptions(
                server_name="sysinfo",
                server_version="2.0.0",
                capabilities=server.get_capabilities(
                    notification_options=NotificationOptions(),
                    experimental_capabilities={},
                ),
            ),
        )


if __name__ == "__main__":
    asyncio.run(main())
