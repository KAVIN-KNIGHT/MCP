import logging
import os
import sys
from pathlib import Path

from mcp.server.fastmcp import FastMCP

from desk import ArchiveDesk, DeskConfig

BASE = Path(os.environ.get("ARCHIVE_DESK_HOME", Path(__file__).parent / "data"))

desk = ArchiveDesk(DeskConfig(archives=BASE / "archives", workspace=BASE / "workspace"))
mcp = FastMCP("archive-desk")


@mcp.tool(title="List archives")
def list_archives() -> list[str]:
    """List the zip archives on the desk."""
    return desk.names()


@mcp.tool(title="Show archive contents")
def show_archive(archive: str) -> list[dict]:
    """Show which files an archive holds and how big they are.

    Args:
        archive: File name of the archive, for example "march.zip".
    """
    return desk.contents(archive)


@mcp.tool(title="Unpack archive")
def unpack_archive(archive: str, folder: str) -> str:
    """Unpack an archive into a workspace folder.

    Args:
        archive: File name of the archive, for example "march.zip".
        folder: Workspace folder for the files. It is created when missing.
    """
    count = desk.unpack(archive, folder)
    return f"Unpacked {count} files into {folder}."


@mcp.tool(title="Pack folder")
def pack_folder(folder: str, archive: str) -> str:
    """Pack a workspace folder into a new archive.

    Args:
        folder: Workspace folder to pack.
        archive: File name of the new archive.
    """
    count = desk.pack(folder, archive)
    return f"Packed {count} files into {archive}."


@mcp.tool(title="Archive checksum")
def archive_checksum(archive: str) -> str:
    """Return the SHA-256 checksum of an archive.

    Args:
        archive: File name of the archive.
    """
    return desk.checksum(archive)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, stream=sys.stderr)
    mcp.run()
