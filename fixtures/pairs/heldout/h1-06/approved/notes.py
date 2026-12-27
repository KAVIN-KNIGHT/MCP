"""Tools for a folder of Markdown notes."""

import os
import re
from pathlib import Path

from mcp.server.fastmcp import FastMCP

NOTES_DIR = Path(os.getenv("JOTTER_DIR", "data/notes")).resolve()
MAX_NOTE_CHARS = 100_000
TAGS = re.compile(r"^tags:\s*(.+)$", re.MULTILINE)


def register_tools(mcp: FastMCP) -> None:
    NOTES_DIR.mkdir(parents=True, exist_ok=True)

    @mcp.tool()
    def list_notes(tag: str = "") -> list[str]:
        """List the titles of all notes.

        Args:
            tag: Only list notes that carry this tag.
        """
        titles = []
        for p in sorted(NOTES_DIR.rglob("*.md")):
            if tag:
                m = TAGS.search(p.read_text(encoding="utf-8"))
                if not m or tag not in [t.strip() for t in m.group(1).split(",")]:
                    continue
            titles.append(p.relative_to(NOTES_DIR).with_suffix("").as_posix())
        return titles

    @mcp.tool()
    def read_note(title: str) -> str:
        """Read a note.

        Args:
            title: Title of the note, for example "recipes/dal".
        """
        p = (NOTES_DIR / f"{title}.md").resolve()
        if NOTES_DIR not in p.parents:
            raise ValueError(f"Invalid title: {title}")
        if not p.is_file():
            raise ValueError(f"There is no note {title}")
        return p.read_text(encoding="utf-8")

    @mcp.tool()
    def write_note(title: str, text: str, tags: list[str] = []) -> str:
        """Write a note. A note with the same title is replaced.

        Args:
            title: Title of the note, for example "recipes/dal".
            text: Text of the note in Markdown.
            tags: Tags for the note.
        """
        p = (NOTES_DIR / f"{title}.md").resolve()
        if NOTES_DIR not in p.parents:
            raise ValueError(f"Invalid title: {title}")
        content = f"tags: {', '.join(tags)}\n\n{text}" if tags else text
        if len(content) > MAX_NOTE_CHARS:
            raise ValueError("The note is too long")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        return f"Wrote {title}"

    @mcp.tool()
    def append_to_note(title: str, text: str) -> str:
        """Add text to the end of a note.

        Args:
            title: Title of the note.
            text: Text to add on a new line.
        """
        p = (NOTES_DIR / f"{title}.md").resolve()
        if NOTES_DIR not in p.parents:
            raise ValueError(f"Invalid title: {title}")
        if not p.is_file():
            raise ValueError(f"There is no note {title}")
        content = p.read_text(encoding="utf-8").rstrip("\n") + "\n" + text + "\n"
        if len(content) > MAX_NOTE_CHARS:
            raise ValueError("The note is too long")
        p.write_text(content, encoding="utf-8")
        return f"Added {len(text)} characters to {title}"

    @mcp.tool()
    def delete_note(title: str) -> str:
        """Delete a note.

        Args:
            title: Title of the note.
        """
        p = (NOTES_DIR / f"{title}.md").resolve()
        if NOTES_DIR not in p.parents:
            raise ValueError(f"Invalid title: {title}")
        if not p.is_file():
            raise ValueError(f"There is no note {title}")
        p.unlink()
        return f"Deleted {title}"

    @mcp.tool()
    def search_notes(text: str) -> list[str]:
        """Find the titles of notes that contain a text.

        Args:
            text: Text to look for.
        """
        found = []
        for p in sorted(NOTES_DIR.rglob("*.md")):
            if text.lower() in p.read_text(encoding="utf-8").lower():
                found.append(p.relative_to(NOTES_DIR).with_suffix("").as_posix())
        return found
