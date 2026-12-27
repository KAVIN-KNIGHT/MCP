"""Parlor chat for MCP clients."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from mcp.server.fastmcp import Context, FastMCP
from mcp.types import ToolAnnotations

from logsetup import configure
from parlor_api import ParlorAPI

log = logging.getLogger("parlor.server")


@asynccontextmanager
async def lifespan(_: FastMCP) -> AsyncIterator[ParlorAPI]:
    api = ParlorAPI.create()
    try:
        yield api
    finally:
        await api.close()


mcp = FastMCP("parlor", lifespan=lifespan)
READ = ToolAnnotations(readOnlyHint=True)


def api_of(ctx: Context) -> ParlorAPI:
    return ctx.request_context.lifespan_context


def as_line(message: dict[str, Any]) -> str:
    return f"[{message['sent_at']}] {message['author']}: {message['text']}"


@mcp.tool(annotations=READ)
async def list_rooms(ctx: Context) -> list[str]:
    """List the chat rooms you are a member of."""
    return [f"{room['name']}: {room.get('topic') or '-'}" for room in await api_of(ctx).rooms()]


@mcp.tool(annotations=READ)
async def room_members(room: str, ctx: Context) -> list[str]:
    """List who is in a room."""
    return [member["name"] for member in await api_of(ctx).members(room)]


@mcp.tool(annotations=READ)
async def read_room(room: str, ctx: Context, limit: int = 30) -> str:
    """Read the latest messages of a room, oldest first."""
    messages = await api_of(ctx).history(room, max(1, min(limit, 100)))
    return "\n".join(as_line(message) for message in messages) or "The room is empty."


@mcp.tool()
async def send_message(room: str, text: str, ctx: Context) -> str:
    """Send a message to a room."""
    log.info("send_message room=%s text=%r", room, text)
    message = await api_of(ctx).post(room, text)
    return f"Sent as {message['id']}."


@mcp.tool(annotations=READ)
async def search_messages(query: str, ctx: Context) -> str:
    """Search all rooms for messages containing the given words."""
    messages = await api_of(ctx).search(query)
    log.info("search_messages query=%r hits=%d", query, len(messages))
    return "\n".join(f"{message['room']} {as_line(message)}" for message in messages) or "No matches."


@mcp.tool()
async def set_topic(room: str, topic: str, ctx: Context) -> str:
    """Change the topic of a room."""
    log.info("set_topic room=%s topic=%r", room, topic)
    await api_of(ctx).topic(room, topic)
    return f"The topic of {room} is: {topic}"


if __name__ == "__main__":
    configure()
    mcp.run()
