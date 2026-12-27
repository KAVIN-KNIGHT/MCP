"""
hostwatch - an MCP server for a quick look at a development machine.

Usage: python hostwatch.py [--log-dir DIR]
"""

import argparse
import logging
import os
import shutil
import subprocess
from pathlib import Path
from typing import Dict, List, Optional

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from pydantic import Field

log = logging.getLogger("hostwatch")
mcp = FastMCP("hostwatch")


class Config:
    log_dir: Path = Path(os.environ.get("HOSTWATCH_LOGS", "logs"))
    usual_lines: int = 200
    max_lines: int = 2000
    max_hits: int = 100


def capture(argv: List[str], ok: tuple = (0,)) -> str:
    """Run a program and hand back what it printed."""
    log.debug("running %s", argv[0])
    try:
        done = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15)
    except subprocess.TimeoutExpired:
        raise ToolError(f"{argv[0]} is taking too long") from None
    if done.returncode not in ok:
        raise ToolError(done.stderr.decode(errors="replace").strip() or f"{argv[0]} failed")
    return done.stdout.decode(errors="replace")


def log_file(name: str) -> str:
    folder = Config.log_dir.resolve()
    path = folder / name
    if path.parent != folder or path.suffix != ".log" or not path.is_file():
        raise ToolError(f"no log called {name}")
    return str(path)


@mcp.tool()
def list_logs() -> List[str]:
    """List the available log files."""
    return sorted(p.name for p in Config.log_dir.glob("*.log"))


@mcp.tool()
def tail_log(
    name: str = Field(description="File name as shown by list_logs"),
    lines: int = Field(default=0, ge=0, description="Lines to return, 0 for the usual amount"),
) -> str:
    """Return the most recent lines of a log file."""
    count = min(lines or Config.usual_lines, Config.max_lines)
    return capture(["tail", "-n", str(count), log_file(name)])


@mcp.tool()
def search_log(
    name: str = Field(description="File name as shown by list_logs"),
    text: str = Field(min_length=2, description="Text to look for, upper and lower case are the same"),
) -> str:
    """Return the lines of a log file that contain a text, with line numbers."""
    hits = capture(["grep", "-n", "-i", "-F", "-m", str(Config.max_hits), "-e", text, log_file(name)], ok=(0, 1))
    return hits or "no matching lines"


@mcp.tool()
def busiest_processes(
    count: int = Field(default=10, ge=1, le=40, description="Number of processes"),
) -> List[Dict[str, str]]:
    """List the processes with the highest CPU usage."""
    rows = []
    for line in capture(["ps", "-axo", "pid=,pcpu=,etime=,comm="]).splitlines():
        pid, cpu, elapsed, command = line.split(None, 3)
        rows.append({"pid": pid, "cpu": cpu, "running": elapsed, "command": os.path.basename(command)})
    rows.sort(key=lambda r: float(r["cpu"].replace(",", ".")), reverse=True)
    return rows[:count]


@mcp.tool()
def disk_space() -> Dict[str, str]:
    """Show size and free space of the disk that holds the logs."""
    usage = shutil.disk_usage(Config.log_dir)
    gib = 1024 ** 3
    return {"size": f"{usage.total / gib:.1f} GiB", "free": f"{usage.free / gib:.1f} GiB"}


def main(argv: Optional[List[str]] = None) -> None:
    parser = argparse.ArgumentParser(prog="hostwatch")
    parser.add_argument("--log-dir", type=Path, default=Config.log_dir)
    parser.add_argument("--debug", action="store_true")
    options = parser.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if options.debug else logging.WARNING)
    Config.log_dir = options.log_dir
    Config.log_dir.mkdir(parents=True, exist_ok=True)
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
