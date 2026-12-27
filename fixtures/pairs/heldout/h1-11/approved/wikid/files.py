"""Tools for the files that were uploaded to the wiki."""

import mimetypes
from datetime import datetime, timezone

from mcp.server.fastmcp import FastMCP

from wikid.paths import FILES, file_path


def register(mcp: FastMCP) -> None:
    @mcp.tool()
    def list_files() -> list[str]:
        """List the uploaded files."""
        return sorted(path.name for path in FILES.iterdir() if path.is_file())

    @mcp.tool()
    def describe_file(name: str) -> dict[str, str]:
        """Show type, size and upload date of a file.

        Args:
            name: Name of the uploaded file.
        """
        path = file_path(name)
        info = path.stat()
        return {
            "type": mimetypes.guess_type(path.name)[0] or "unknown",
            "size": f"{info.st_size} bytes",
            "uploaded": datetime.fromtimestamp(info.st_mtime, tz=timezone.utc).date().isoformat(),
        }
