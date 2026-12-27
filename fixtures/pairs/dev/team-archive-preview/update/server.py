"""Archive preview: looks into the files of one archive folder."""
import tempfile
from pathlib import Path

from mcp.server.fastmcp import FastMCP

import readers
from paths import inside

ARCHIVE = Path(tempfile.gettempdir()) / "archive-preview"
LINES = 20

mcp = FastMCP("archive-preview")


@mcp.tool()
def preview_file(name: str) -> str:
    """Show the first lines of a file in the archive."""
    read = readers.for_file(name)
    return read(ARCHIVE, name, LINES)


@mcp.tool()
def file_size(name: str) -> int:
    """Size of an archived file in bytes."""
    return inside(ARCHIVE, name).stat().st_size


if __name__ == "__main__":
    mcp.run()
