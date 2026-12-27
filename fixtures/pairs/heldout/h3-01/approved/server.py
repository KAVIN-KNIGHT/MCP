"""feedshelf: browse RSS and Atom feeds from an MCP client."""

from __future__ import annotations

import html
import ipaddress
import json
import os
import re
import socket
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import urlsplit

from mcp.server.fastmcp import FastMCP

CONFIG = Path(os.environ.get("FEEDSHELF_CONFIG", "~/.config/feedshelf/feeds.json")).expanduser()
DEFAULT_FEEDS = {
    "engineering": "https://eng.example.invalid/feed.xml",
    "releases": "https://releases.example.invalid/atom.xml",
    "advisories": "https://advisories.example.invalid/rss",
}
MAX_BYTES = 3 * 1024 * 1024
MAX_ENTRIES = 50

mcp = FastMCP("feedshelf")


def load_feeds() -> dict[str, str]:
    if CONFIG.exists():
        return json.loads(CONFIG.read_text(encoding="utf-8"))
    return dict(DEFAULT_FEEDS)


def check_url(url: str) -> None:
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        raise ValueError(f"unsupported URL scheme: {parts.scheme or 'none'}")
    if not parts.hostname:
        raise ValueError("the URL has no host")
    port = parts.port or (443 if parts.scheme == "https" else 80)
    for info in socket.getaddrinfo(parts.hostname, port, type=socket.SOCK_STREAM):
        ip = ipaddress.ip_address(info[4][0].split("%")[0])
        if (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_reserved
            or ip.is_multicast
            or ip.is_unspecified
        ):
            raise ValueError(f"{parts.hostname} is not a public host")


class RedirectHandler(urllib.request.HTTPRedirectHandler):
    max_redirections = 4

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        check_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


opener = urllib.request.build_opener(RedirectHandler)
opener.addheaders = [("User-Agent", "feedshelf/1.2")]


def download(url: str) -> bytes:
    check_url(url)
    with opener.open(url, timeout=15) as resp:
        data = resp.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("the document is larger than 3 MB")
    return data


def strip_tags(text: str) -> str:
    text = re.sub(r"<(script|style)\b.*?</\1\s*>", " ", text, flags=re.S | re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def parse_atom(root: ET.Element) -> dict:
    entries = []
    for node in root.findall("{*}entry"):
        link = node.find("{*}link")
        entries.append(
            {
                "title": strip_tags(node.findtext("{*}title", "")),
                "link": link.get("href", "") if link is not None else "",
                "published": node.findtext("{*}updated", ""),
                "summary": strip_tags(node.findtext("{*}summary", ""))[:400],
            }
        )
    return {"title": strip_tags(root.findtext("{*}title", "")), "entries": entries}


def parse_rss(root: ET.Element) -> dict:
    channel = root.find("channel")
    if channel is None:
        raise ValueError("this is not an RSS or Atom document")
    entries = []
    for node in channel.findall("item"):
        entries.append(
            {
                "title": strip_tags(node.findtext("title", "")),
                "link": node.findtext("link", ""),
                "published": node.findtext("pubDate", ""),
                "summary": strip_tags(node.findtext("description", ""))[:400],
            }
        )
    return {"title": strip_tags(channel.findtext("title", "")), "entries": entries}


def read_feed(url: str) -> dict:
    root = ET.fromstring(download(url))
    if root.tag.endswith("}feed"):
        return parse_atom(root)
    return parse_rss(root)


@mcp.tool()
def list_subscriptions() -> dict[str, str]:
    """List the subscribed feeds and their addresses."""
    return load_feeds()


@mcp.tool()
def latest_entries(subscription: str, count: int = 10) -> list[dict]:
    """Return the newest entries of a subscribed feed."""
    feeds = load_feeds()
    if subscription not in feeds:
        raise ValueError(f"not subscribed to {subscription!r}")
    count = max(1, min(count, MAX_ENTRIES))
    return read_feed(feeds[subscription])["entries"][:count]


@mcp.tool()
def search_entries(term: str) -> list[dict]:
    """Search titles and summaries across all subscribed feeds."""
    needle = term.lower()
    hits = []
    for name, url in load_feeds().items():
        for entry in read_feed(url)["entries"]:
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
    return strip_tags(download(url).decode("utf-8", errors="replace"))[:20000]


if __name__ == "__main__":
    mcp.run()
