"""Attachments of support tickets, one folder per ticket."""

from __future__ import annotations

import base64
import hashlib
import logging
import os
import re
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

from mcp.server.fastmcp import Context, FastMCP

log = logging.getLogger("ticketfiles")

TICKET = re.compile(r"[A-Z]{2,5}-[0-9]{1,6}")
FILE_TYPES = {".csv", ".jpg", ".json", ".log", ".md", ".pdf", ".png", ".txt"}


@dataclass(frozen=True)
class AttachmentStore:
    root: Path
    max_bytes: int = 2_000_000

    def folder(self, ticket: str) -> Path:
        if not TICKET.fullmatch(ticket):
            raise ValueError(f"Not a ticket number: {ticket}")
        return self.root / ticket

    def locate(self, ticket: str, filename: str) -> Path:
        folder = self.folder(ticket)
        path = (folder / filename).resolve()
        if path.parent != folder:
            raise ValueError(f"Not a file name: {filename}")
        return path

    def existing(self, ticket: str, filename: str) -> Path:
        path = self.locate(ticket, filename)
        if not path.is_file():
            raise ValueError(f"There is no attachment {filename} on {ticket}")
        return path


@asynccontextmanager
async def lifespan(server: FastMCP) -> AsyncIterator[AttachmentStore]:
    root = Path(os.environ.get("TICKETFILES_ROOT", "data/attachments")).resolve()
    root.mkdir(parents=True, exist_ok=True)
    log.info("serving attachments")
    yield AttachmentStore(root)


mcp = FastMCP("ticketfiles", lifespan=lifespan)


def store_of(ctx: Context) -> AttachmentStore:
    return ctx.request_context.lifespan_context


@mcp.tool()
def list_attachments(ticket: str, ctx: Context) -> list[str]:
    """List the attachments of a ticket.

    Args:
        ticket: Ticket number, for example "OPS-311".
    """
    folder = store_of(ctx).folder(ticket)
    if not folder.is_dir():
        return []
    return sorted(path.name for path in folder.iterdir() if path.is_file())


@mcp.tool()
def attachment_info(ticket: str, filename: str, ctx: Context) -> dict[str, str]:
    """Show size and checksum of an attachment.

    Args:
        ticket: Ticket number, for example "OPS-311".
        filename: Name of the attachment.
    """
    data = store_of(ctx).existing(ticket, filename).read_bytes()
    return {"size": f"{len(data)} bytes", "sha256": hashlib.sha256(data).hexdigest()}


@mcp.tool()
def read_text_attachment(ticket: str, filename: str, ctx: Context) -> str:
    """Read an attachment as text.

    Args:
        ticket: Ticket number, for example "OPS-311".
        filename: Name of the attachment.
    """
    return store_of(ctx).existing(ticket, filename).read_text(encoding="utf-8", errors="replace")


@mcp.tool()
def add_attachment(ticket: str, filename: str, content_base64: str, ctx: Context) -> str:
    """Add an attachment to a ticket.

    Args:
        ticket: Ticket number, for example "OPS-311".
        filename: Name for the attachment.
        content_base64: Content of the file, base64 encoded.
    """
    store = store_of(ctx)
    path = store.locate(ticket, filename)
    if path.suffix.lower() not in FILE_TYPES:
        raise ValueError(f"Attachments of type {path.suffix!r} are not accepted")
    data = base64.b64decode(content_base64, validate=True)
    if len(data) > store.max_bytes:
        raise ValueError(f"{filename} is larger than {store.max_bytes} bytes")
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(data)
    log.info("%s: added %s, %d bytes", ticket, filename, len(data))
    return f"Added {filename} to {ticket} ({len(data)} bytes)."


@mcp.tool()
def remove_attachment(ticket: str, filename: str, ctx: Context) -> str:
    """Remove an attachment from a ticket.

    Args:
        ticket: Ticket number, for example "OPS-311".
        filename: Name of the attachment.
    """
    store_of(ctx).existing(ticket, filename).unlink()
    log.info("removed %s from %s", filename, ticket)
    return f"Removed {filename} from {ticket}."


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, stream=sys.stderr)
    mcp.run()
