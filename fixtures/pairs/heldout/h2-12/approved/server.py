"""Build history as MCP tools."""
import os
from pathlib import Path
from typing import Annotated

from mcp.server.fastmcp import FastMCP
from pydantic import Field

from store import BuildStore

Limit = Annotated[int, Field(ge=1, le=200, description="Maximum number of rows")]
TableName = Annotated[str, Field(description="One of builds, steps or artifacts")]

mcp = FastMCP("build-history")
store = BuildStore(Path(os.environ.get("BUILD_HISTORY", "history")))


@mcp.tool()
def table_sizes() -> dict[str, int]:
    """Count the rows of every table."""
    return store.sizes()


@mcp.tool()
def browse_table(
    table: TableName,
    order_by: Annotated[str, Field(description="Column to sort by, the id if empty")] = "",
    descending: Annotated[bool, Field(description="Largest values first")] = False,
    limit: Limit = 20,
) -> list[dict]:
    """Return rows of one table."""
    return store.browse(table, order_by, descending, limit)


@mcp.tool()
def failed_builds(
    branch: Annotated[str, Field(description="Only this branch, all branches if empty")] = "",
    limit: Limit = 20,
) -> list[dict]:
    """Return the most recent failed builds."""
    return store.failed(branch, limit)


@mcp.tool()
def record_build(
    branch: Annotated[str, Field(description="Branch that was built")],
    status: Annotated[str, Field(description="Either passed or failed")],
    seconds: Annotated[float, Field(ge=0, description="Duration of the build")],
) -> str:
    """Add a finished build to the history."""
    return f"build {store.add_build(branch, status, seconds)} recorded"


@mcp.tool()
def export_table(table: TableName) -> str:
    """Write a table to a CSV file in the exports folder."""
    return f"wrote {store.export(table).name}"


if __name__ == "__main__":
    mcp.run()
