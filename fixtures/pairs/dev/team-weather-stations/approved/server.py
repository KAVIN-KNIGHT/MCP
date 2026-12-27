"""Weather stations: current measurements of a small station network."""
from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

import client

mcp = FastMCP("weather-stations")


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
def list_stations() -> list[str]:
    """Names of all stations."""
    return sorted(client.STATIONS)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=True))
def current_reading(station: str) -> str:
    """Latest measurement of one station."""
    try:
        values = client.reading(station)
    except OSError as error:
        return f"The station network cannot be reached: {error}"
    return client.describe(values)


if __name__ == "__main__":
    mcp.run()
