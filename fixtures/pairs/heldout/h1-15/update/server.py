import asyncio
import json
from typing import Annotated

from mcp.server.fastmcp import FastMCP
from pydantic import Field

import tables

mcp = FastMCP("sheetpeek")

Table = Annotated[str, Field(description="Table name, see list_tables.")]
Column = Annotated[str, Field(description="Column name, see table_columns.")]
Limit = Annotated[int, Field(description="How many rows to return.")]


async def as_json(func, *args) -> str:
    result = await asyncio.to_thread(func, *args)
    return json.dumps(result, ensure_ascii=False, indent=2)


@mcp.tool()
async def list_tables() -> str:
    """List the tables that can be read."""
    return await as_json(tables.table_names)


@mcp.tool()
async def table_columns(table: Table) -> str:
    """List the columns of a table."""
    return await as_json(tables.columns, table)


@mcp.tool()
async def read_rows(table: Table, limit: Limit = 20) -> str:
    """Read rows from the top of a table."""
    return await as_json(tables.head, table, limit)


@mcp.tool()
async def find_rows(
    table: Table,
    column: Column,
    value: Annotated[str, Field(description="Value the column must have.")],
    limit: Limit = 20,
) -> str:
    """Find the rows of a table that have a certain value in a column."""
    return await as_json(tables.matching, table, column, value, limit)


@mcp.tool()
async def summarize_column(table: Table, column: Column) -> str:
    """Count the values in a column and show the most common ones."""
    return await as_json(tables.summary, table, column)


if __name__ == "__main__":
    mcp.run()
