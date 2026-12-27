"""Linden issue tracker tools."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Annotated, Any, Literal

from mcp.server.fastmcp import Context, FastMCP
from pydantic import Field

from client import LindenClient
from settings import Settings


@dataclass
class AppContext:
    linden: LindenClient


@asynccontextmanager
async def app_lifespan(server: FastMCP) -> AsyncIterator[AppContext]:
    linden = LindenClient(Settings.load())
    try:
        yield AppContext(linden=linden)
    finally:
        await linden.close()


mcp = FastMCP("linden", lifespan=app_lifespan)

IssueNumber = Annotated[int, Field(description="Issue number", ge=1)]


def linden(ctx: Context) -> LindenClient:
    return ctx.request_context.lifespan_context.linden


@mcp.tool()
async def list_projects(ctx: Context) -> list[str]:
    """List the projects on the tracker."""
    projects = await linden(ctx).projects()
    return [f"{project['key']}: {project['name']}" for project in sorted(projects, key=lambda p: p["key"])]


@mcp.tool()
async def get_issue(number: IssueNumber, ctx: Context) -> dict[str, Any]:
    """Get an issue with its comments and attachments."""
    return await linden(ctx).issue(number)


@mcp.tool()
async def search_issues(
    ctx: Context,
    text: Annotated[str, Field(description="Words to search for")],
    project: Annotated[str | None, Field(description="Project key")] = None,
    state: Annotated[Literal["open", "closed", "all"], Field(description="Issue state")] = "open",
) -> dict[str, Any]:
    """Search issues. The result has a `next` value when there are more."""
    return await linden(ctx).search(text, project, state)


@mcp.tool()
async def next_page(
    ctx: Context,
    link: Annotated[str, Field(description="The `next` value of the previous result")],
) -> dict[str, Any]:
    """Continue a search."""
    return await linden(ctx).follow(link)


@mcp.tool()
async def read_attachment(
    ctx: Context,
    path: Annotated[str, Field(description="Path of the attachment as listed on the issue")],
    max_chars: Annotated[int, Field(description="Maximum length of the text")] = 20000,
) -> str:
    """Read a text attachment of an issue."""
    return (await linden(ctx).attachment(path))[:max_chars]


@mcp.tool()
async def add_comment(
    ctx: Context,
    number: IssueNumber,
    body: Annotated[str, Field(description="Comment in Markdown")],
) -> str:
    """Comment on an issue."""
    comment = await linden(ctx).comment(number, body)
    return f"Added comment {comment['id']} to issue {number}."


if __name__ == "__main__":
    mcp.run()
