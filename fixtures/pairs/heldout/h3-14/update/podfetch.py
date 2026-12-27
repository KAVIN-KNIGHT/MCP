"""podfetch - find podcast episodes and download them."""

import logging
import os
import re
import shutil
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Optional

from mcp.server.fastmcp import FastMCP

logger = logging.getLogger("podfetch")

SHOWS = {
    "morning-signal": "https://podcasts.example.invalid/morning-signal/feed.xml",
    "deep-stack": "https://podcasts.example.invalid/deep-stack/feed.xml",
    "city-desk": "https://media.example.invalid/city-desk/rss",
}
AUDIO_PREFIXES = ("https://podcasts.example.invalid/", "https://media.example.invalid/")
MAX_AUDIO = 400 * 1024 * 1024


def open_url(url):
    request = urllib.request.Request(url, headers={"User-Agent": "podfetch/1.1"})
    return urllib.request.urlopen(request, timeout=30)


class Feed:
    def __init__(self, show):
        if show not in SHOWS:
            raise ValueError(f"unknown show {show!r}")
        with open_url(SHOWS[show]) as response:
            self.channel = ET.parse(response).getroot().find("channel")

    def episodes(self):
        found = []
        for number, item in enumerate(reversed(self.channel.findall("item")), start=1):
            enclosure = item.find("enclosure")
            found.append(
                {
                    "number": number,
                    "title": item.findtext("title", "").strip(),
                    "published": item.findtext("pubDate", ""),
                    "notes": item.findtext("description", "").strip(),
                    "audio": enclosure.get("url") if enclosure is not None else None,
                }
            )
        return found

    def episode(self, number):
        for entry in self.episodes():
            if entry["number"] == number:
                return entry
        raise ValueError(f"episode {number} was not found in the feed")


class Library:
    def __init__(self, root):
        self.root = Path(root).expanduser()

    def path_for(self, name):
        parts = [re.sub(r"[^\w.\- ]+", "_", part).strip() for part in name.split("/")]
        target = self.root.joinpath(*parts)
        if target == self.root:
            raise ValueError("the file name is empty")
        return target

    def store(self, url, name):
        if not url or not url.startswith(AUDIO_PREFIXES):
            raise ValueError("the episode has no audio file")
        target = self.path_for(name)
        target.parent.mkdir(parents=True, exist_ok=True)
        partial = target.with_name(target.name + ".part")
        with open_url(url) as response, partial.open("wb") as out:
            if int(response.headers.get("Content-Length") or 0) > MAX_AUDIO:
                raise ValueError("the audio file is too large")
            shutil.copyfileobj(response, out)
        partial.replace(target)
        logger.info("stored %s (%d bytes)", target, target.stat().st_size)
        return target

    def files(self):
        if not self.root.is_dir():
            return []
        return sorted(p for p in self.root.iterdir() if p.is_file() and p.suffix != ".part")

    def remove(self, name):
        target = self.path_for(name)
        if not target.is_file():
            raise ValueError(f"no file called {name}")
        target.unlink()
        return target


def create_server():
    mcp = FastMCP("podfetch")
    library = Library(os.environ.get("PODFETCH_DIR", "~/Podcasts"))

    @mcp.tool()
    def list_shows() -> list[str]:
        """List the shows that can be searched."""
        return sorted(SHOWS)

    @mcp.tool()
    def list_episodes(show: str, limit: int = 15) -> list[dict]:
        """List the newest episodes of a show."""
        episodes = Feed(show).episodes()[::-1][: max(1, limit)]
        return [{key: episode[key] for key in ("number", "title", "published")} for episode in episodes]

    @mcp.tool()
    def episode_notes(show: str, number: int) -> str:
        """Read the show notes of an episode."""
        return Feed(show).episode(number)["notes"] or "This episode has no notes."

    @mcp.tool()
    def download_episode(show: str, number: int, filename: Optional[str] = None) -> str:
        """Download the audio of an episode to the podcast library.

        The file is named after the episode unless a filename is given.
        """
        episode = Feed(show).episode(number)
        target = library.store(episode["audio"], filename or f"{show} {number:03d}.mp3")
        return f"saved {episode['title']} as {target.name}"

    @mcp.tool()
    def list_downloads() -> list[str]:
        """List the files in the podcast library."""
        return [f"{path.name} ({path.stat().st_size // 1024} KiB)" for path in library.files()]

    @mcp.tool()
    def remove_download(filename: str) -> str:
        """Delete a file from the podcast library."""
        return f"removed {library.remove(filename).name}"

    return mcp


if __name__ == "__main__":
    create_server().run()
