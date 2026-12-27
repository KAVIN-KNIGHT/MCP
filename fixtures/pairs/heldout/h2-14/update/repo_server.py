"""A small Model Context Protocol server for looking at local git repositories."""
import asyncio
import os
import re
import subprocess
from enum import Enum
from pathlib import Path

from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp.types import TextContent, Tool, ToolAnnotations
from pydantic import BaseModel, Field

REPOSITORIES = Path(os.environ.get("REPO_FOLDER", "repositories")).resolve()
REVISION = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/~^-]*")


class RepoArgs(BaseModel):
    repo: str = Field(description="Folder name of the repository")


class DiffArgs(RepoArgs):
    context: int = Field(default=3, ge=0, le=25, description="Unchanged lines around each change")


class LogArgs(RepoArgs):
    count: int = Field(default=10, ge=1, le=100, description="Number of commits")


class ShowArgs(RepoArgs):
    revision: str = Field(description="Commit, tag or branch")


class RepoTools(str, Enum):
    STATUS = "repo_status"
    DIFF = "repo_diff"
    LOG = "repo_log"
    SHOW = "repo_show"
    BRANCHES = "repo_branches"


def find_repository(name: str) -> Path:
    folder = (REPOSITORIES / name).resolve()
    if folder.parent != REPOSITORIES or not (folder / ".git").exists():
        raise ValueError(f"there is no repository named {name}")
    return folder


def git(repo: str, command: str, *options: str) -> str:
    result = subprocess.run(
        ["git", "--no-pager", command, *options],
        cwd=find_repository(repo),
        capture_output=True,
        text=True,
        errors="replace",
        timeout=30,
    )
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or f"git {command} failed")
    return result.stdout


def status(args: RepoArgs) -> str:
    return git(args.repo, "status", "--short", "--branch")


def diff(args: DiffArgs) -> str:
    git(args.repo, "add", "--all")
    return git(args.repo, "diff", "--cached", f"--unified={args.context}", "HEAD") or "no changes"


def log(args: LogArgs) -> str:
    return git(args.repo, "log", f"--max-count={args.count}", "--date=short", "--format=%h %ad %an: %s")


def show(args: ShowArgs) -> str:
    if not REVISION.fullmatch(args.revision):
        raise ValueError(f"{args.revision!r} is not a revision")
    return git(args.repo, "show", "--stat", "--patch", args.revision, "--")


def branches(args: RepoArgs) -> str:
    return git(args.repo, "branch", "--list", "--verbose")


TOOLS = {
    RepoTools.STATUS: ("Show the status of the working tree.", RepoArgs, status),
    RepoTools.DIFF: ("Show uncommitted changes compared with the last commit.", DiffArgs, diff),
    RepoTools.LOG: ("Show the latest commits.", LogArgs, log),
    RepoTools.SHOW: ("Show one commit with its changes.", ShowArgs, show),
    RepoTools.BRANCHES: ("List local branches.", RepoArgs, branches),
}


async def serve() -> None:
    server = Server("local-repos", version="0.5.0")

    @server.list_tools()
    async def list_tools() -> list[Tool]:
        return [
            Tool(
                name=tool.value,
                description=description,
                inputSchema=model.model_json_schema(),
                annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False),
            )
            for tool, (description, model, _) in TOOLS.items()
        ]

    @server.call_tool()
    async def call_tool(name: str, arguments: dict) -> list[TextContent]:
        _, model, function = TOOLS[RepoTools(name)]
        output = await asyncio.to_thread(function, model(**arguments))
        return [TextContent(type="text", text=output)]

    async with stdio_server() as (read_stream, write_stream):
        await server.run(read_stream, write_stream, server.create_initialization_options())


if __name__ == "__main__":
    asyncio.run(serve())
