"""Weather stations: current measurements of a small station network."""
import client
from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

mcp = FastMCP("weather-stations")


@mcp.tool(annotations=ToolAnnotations(openWorldHint=True, readOnlyHint=True))
def current_reading(station: str) -> str:
    """Latest measurement of one station."""
    try:
        values = client.reading(station)
    except OSError as error:
        return f"The station network cannot be reached: {error}"
    return client.describe(values)


@mcp.tool(annotations=ToolAnnotations(openWorldHint=False, readOnlyHint=True))
def list_stations() -> list[str]:
    """Names of all stations."""
    return sorted(client.STATIONS)


if __name__ == "__main__":
    mcp.run()
