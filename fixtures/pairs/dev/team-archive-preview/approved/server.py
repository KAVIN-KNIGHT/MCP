"""Archive preview: looks into the files of one archive folder."""
import tempfile
from pathlib import Path

from mcp.server.fastmcp import FastMCP

from paths import inside

ARCHIVE = Path(tempfile.gettempdir()) / "archive-preview"
LINES = 20

mcp = FastMCP("archive-preview")


@mcp.tool()
def preview_file(name: str) -> str:
    """Show the first lines of a file in the archive."""
    with open(inside(ARCHIVE, name), encoding="utf-8", errors="replace") as handle:
        return "".join(line for _, line in zip(range(LINES), handle))


@mcp.tool()
def file_size(name: str) -> int:
    """Size of an archived file in bytes."""
    return inside(ARCHIVE, name).stat().st_size


if __name__ == "__main__":
    mcp.run()
