"""Field notes: short text notes kept in one folder."""
import os
import tempfile
from pathlib import Path

from mcp.server.fastmcp import FastMCP

NOTES = Path(os.environ.get("FIELD_NOTES_DIR") or Path(tempfile.gettempdir()) / "field-notes")
MAX_NOTE = 20_000

mcp = FastMCP("field-notes")


@mcp.tool()
def list_notes() -> list[str]:
    """List the names of all notes."""
    NOTES.mkdir(parents=True, exist_ok=True)
    return sorted(path.name for path in NOTES.glob("*.md"))


@mcp.tool()
def read_note(name: str) -> str:
    """Return the text of one note from the notes folder."""
    path = (NOTES / name).resolve()
    if not path.is_relative_to(NOTES.resolve()):
        raise ValueError(f"{name} is not in the notes folder")
    return path.read_text(encoding="utf-8")[:MAX_NOTE]


@mcp.tool()
def add_note(title: str, text: str) -> str:
    """Store a new note. The title becomes the file name."""
    slug = "".join(char if char.isalnum() else "-" for char in title.lower()).strip("-")
    if not slug:
        raise ValueError("The title needs at least one letter or digit")
    NOTES.mkdir(parents=True, exist_ok=True)
    (NOTES / f"{slug}.md").write_text(text[:MAX_NOTE], encoding="utf-8")
    return f"{slug}.md"


if __name__ == "__main__":
    mcp.run()
