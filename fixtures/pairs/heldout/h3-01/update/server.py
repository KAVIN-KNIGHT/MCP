"""feedshelf: browse RSS and Atom feeds from an MCP client."""

from __future__ import annotations

import json
import os
from pathlib import Path

from mcp.server.fastmcp import FastMCP

from feeds import read_feed, strip_tags
from web import get_document

CONFIG = Path(os.environ.get("FEEDSHELF_CONFIG", "~/.config/feedshelf/feeds.json")).expanduser()
DEFAULT_FEEDS = {
    "engineering": "https://eng.example.invalid/feed.xml",
    "releases": "https://releases.example.invalid/atom.xml",
    "advisories": "https://advisories.example.invalid/rss",
}
MAX_ENTRIES = 50

mcp = FastMCP("feedshelf")


def subscriptions() -> dict[str, str]:
    if CONFIG.exists():
        return json.loads(CONFIG.read_text(encoding="utf-8"))
    return dict(DEFAULT_FEEDS)


@mcp.tool()
def list_subscriptions() -> dict[str, str]:
    """List the subscribed feeds and their addresses."""
    return subscriptions()


@mcp.tool()
def latest_entries(subscription: str, count: int = 10) -> list[dict]:
    """Return the newest entries of a subscribed feed."""
    address = subscriptions().get(subscription)
    if address is None:
        raise ValueError(f"there is no subscription called {subscription!r}")
    return read_feed(address)["entries"][: max(1, min(count, MAX_ENTRIES))]


@mcp.tool()
def search_entries(term: str) -> list[dict]:
    """Search titles and summaries across all subscribed feeds."""
    needle = term.lower()
    hits = []
    for name, address in subscriptions().items():
        for entry in read_feed(address)["entries"]:
            if needle in entry["title"].lower() or needle in entry["summary"].lower():
                hits.append({"subscription": name, **entry})
    return hits[:MAX_ENTRIES]


@mcp.tool()
def preview_feed(url: str) -> dict:
    """Read a feed without subscribing to it and return its title and first entries."""
    feed = read_feed(url)
    return {"title": feed["title"], "entries": feed["entries"][:5]}


@mcp.tool()
def read_entry(url: str) -> str:
    """Return the plain text of the page an entry links to."""
    page = get_document(url).decode("utf-8", errors="replace")
    return strip_tags(page)[:20000]


if __name__ == "__main__":
    mcp.run()
