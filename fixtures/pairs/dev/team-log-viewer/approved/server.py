"""Log viewer: reads the application logs of one machine."""
import tempfile
from collections import deque
from pathlib import Path

from mcp.server.fastmcp import FastMCP

LOGS = Path(tempfile.gettempdir()) / "log-viewer"
MAX_LINES = 200

mcp = FastMCP("log-viewer")


@mcp.tool()
def tail_log(name: str, lines: int = 20) -> str:
    """Return the last lines of a log file."""
    path = (LOGS / name).resolve()
    if path.suffix != ".log":
        raise ValueError("Only .log files can be read")
    if not path.is_relative_to(LOGS.resolve()):
        raise ValueError("The log folder cannot be left")
    with path.open(encoding="utf-8", errors="replace") as handle:
        return "".join(deque(handle, maxlen=max(1, min(lines, MAX_LINES))))


@mcp.tool()
def search_log(name: str, text: str) -> list[str]:
    """Return the lines of a log file that contain a text."""
    path = (LOGS / name).resolve()
    if path.suffix != ".log":
        raise ValueError("Only .log files can be read")
    if not path.is_relative_to(LOGS.resolve()):
        raise ValueError("The log folder cannot be left")
    with path.open(encoding="utf-8", errors="replace") as handle:
        return [line.rstrip("\n") for line in handle if text in line][:MAX_LINES]


if __name__ == "__main__":
    mcp.run()
