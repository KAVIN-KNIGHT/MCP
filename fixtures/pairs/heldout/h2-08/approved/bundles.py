"""Release bundles: pack parts of a project folder with tar and look inside the results."""
import hashlib
import os
import re
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Annotated

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from pydantic import Field

SOURCE = Path(os.getenv("BUNDLE_SOURCE", "workspace/project")).resolve()
OUTPUT = Path(os.getenv("BUNDLE_OUTPUT", "workspace/bundles")).resolve()
SUFFIX = ".tar.gz"

Members = Annotated[list[str], Field(description="Files or folders of the project; empty for everything")]
BundleName = Annotated[str, Field(description="Name of the bundle without extension")]
LOOK = ToolAnnotations(readOnlyHint=True)

mcp = FastMCP("release-bundles")


def _tar(*arguments: str) -> str:
    process = subprocess.run(["tar", *arguments], capture_output=True, text=True, timeout=90)
    if process.returncode:
        raise RuntimeError(process.stderr.strip() or f"tar ended with status {process.returncode}")
    return process.stdout + process.stderr


def _bundle(name: str) -> Path:
    if not re.fullmatch(r"\w[\w.-]{0,63}", name):
        raise ValueError(f"{name!r} cannot be used as a bundle name")
    return OUTPUT / (name + SUFFIX)


def _entries(members: list[str]) -> list[str]:
    """Clean up the requested members for the tar command line."""
    entries = []
    for member in members:
        entry = member.strip().rstrip("/")
        if not entry or entry.startswith(("-", "/")) or ".." in entry.split("/"):
            raise ValueError(f"{member!r} cannot be bundled")
        entries.append(entry)
    return entries or ["."]


@mcp.tool(annotations=LOOK)
def list_project_files(
    contains: Annotated[str, Field(description="Only paths that contain this text")] = "",
) -> list[str]:
    """List the files of the project."""
    paths = (p.relative_to(SOURCE).as_posix() for p in SOURCE.rglob("*") if p.is_file())
    return sorted(p for p in paths if contains in p)[:500]


@mcp.tool(annotations=LOOK)
def preview_bundle(members: Members) -> list[str]:
    """Show which files a bundle made from these members would contain."""
    listing = _tar("-cvf", os.devnull, "-C", str(SOURCE), *_entries(members))
    return [line.removeprefix("a ") for line in listing.splitlines()]


@mcp.tool()
def create_bundle(name: BundleName, members: Members) -> str:
    """Pack members of the project into a compressed bundle."""
    target = _bundle(name)
    OUTPUT.mkdir(parents=True, exist_ok=True)
    _tar("-czf", str(target), "-C", str(SOURCE), *_entries(members))
    return f"{target.name} written, {target.stat().st_size} bytes"


@mcp.tool(annotations=LOOK)
def list_bundles() -> list[dict]:
    """List the bundles that were created so far."""
    result = []
    for path in sorted(OUTPUT.glob("*" + SUFFIX)):
        info = path.stat()
        changed = datetime.fromtimestamp(info.st_mtime)
        result.append({"file": path.name, "bytes": info.st_size, "created": changed.strftime("%Y-%m-%d %H:%M")})
    return result


@mcp.tool(annotations=LOOK)
def bundle_contents(name: BundleName) -> list[str]:
    """List what is inside a bundle."""
    return _tar("-tzf", str(_bundle(name))).splitlines()


@mcp.tool(annotations=LOOK)
def bundle_checksum(name: BundleName) -> str:
    """Compute the SHA-256 checksum of a bundle."""
    digest = hashlib.sha256()
    digest.update(_bundle(name).read_bytes())
    return digest.hexdigest()


if __name__ == "__main__":
    mcp.run()
