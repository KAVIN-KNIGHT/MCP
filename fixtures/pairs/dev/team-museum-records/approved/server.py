"""Museum records: read-only access to the catalogue cards."""
from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

import records

mcp = FastMCP("museum-records")
READ_ONLY = ToolAnnotations(readOnlyHint=True, openWorldHint=False)


@mcp.tool(annotations=READ_ONLY)
def show_card(number: str) -> str:
    """Show the full text of a catalogue card."""
    return records.load_card(number)


@mcp.tool(annotations=READ_ONLY)
def card_headline(number: str) -> str:
    """Show only the first line of a catalogue card."""
    text = records.load_card(number)
    return text.splitlines()[0] if text.strip() else "(empty card)"


@mcp.tool(annotations=READ_ONLY)
def catalogue_size() -> int:
    """Number of cards in the catalogue."""
    return records.count_cards()


if __name__ == "__main__":
    mcp.run()
