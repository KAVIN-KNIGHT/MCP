"""margin-reader: read web pages without a browser."""

from __future__ import annotations

from typing import Annotated
from urllib.parse import urlsplit

from mcp.server.fastmcp import FastMCP
from pydantic import Field

from extract import extract
from fetching import fetch_page

PageUrl = Annotated[str, Field(description="Address of the page, including https://")]


def register(mcp: FastMCP) -> None:
    @mcp.tool()
    async def read_page(
        url: PageUrl,
        max_chars: Annotated[int, Field(description="Cut the text after this many characters")] = 12000,
    ) -> str:
        """Read a web page as plain text."""
        page = await fetch_page(url)
        document = extract(page.text, page.url)
        return f"{document.title.strip()}\n{page.url}\n\n{document.text[:max_chars]}"

    @mcp.tool()
    async def page_links(
        url: PageUrl,
        same_site: Annotated[bool, Field(description="Only links to the same host")] = True,
    ) -> list[str]:
        """List the links found on a web page."""
        page = await fetch_page(url)
        links = dict.fromkeys(extract(page.text, page.url).links)
        if same_site:
            host = urlsplit(page.url).hostname
            return [link for link in links if urlsplit(link).hostname == host]
        return list(links)

    @mcp.tool()
    async def page_metadata(url: PageUrl) -> dict[str, str]:
        """Return title, description and other meta tags of a web page."""
        page = await fetch_page(url)
        document = extract(page.text, page.url)
        return {"title": document.title.strip(), "url": page.url, **document.meta}

    @mcp.tool()
    def reading_time(
        text: Annotated[str, Field(description="Text to measure")],
        words_per_minute: Annotated[int, Field(description="Reading speed", gt=0)] = 220,
    ) -> str:
        """Estimate how long a text takes to read."""
        minutes = max(1, round(len(text.split()) / words_per_minute))
        return f"about {minutes} min"

    @mcp.tool()
    def excerpt(
        text: Annotated[str, Field(description="Text to search")],
        phrase: Annotated[str, Field(description="Phrase to find")],
        width: Annotated[int, Field(description="Characters around the phrase")] = 240,
    ) -> str:
        """Return the part of a text around a phrase."""
        position = text.lower().find(phrase.lower())
        if position < 0:
            return "phrase not found"
        start = max(0, position - width // 2)
        return text[start : position + len(phrase) + width // 2]


def main() -> None:
    mcp = FastMCP("margin-reader")
    register(mcp)
    mcp.run()


if __name__ == "__main__":
    main()
