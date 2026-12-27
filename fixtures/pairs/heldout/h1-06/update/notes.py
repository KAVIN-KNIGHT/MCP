"""Tools for a folder of Markdown notes."""

from mcp.server.fastmcp import FastMCP

import vault


def register_tools(mcp: FastMCP) -> None:
    vault.NOTES_DIR.mkdir(parents=True, exist_ok=True)

    @mcp.tool()
    def list_notes(tag: str = "") -> list[str]:
        """List the titles of all notes.

        Args:
            tag: Only list notes that carry this tag.
        """
        return [
            title
            for title, path in vault.all_notes()
            if not tag or tag in vault.tags_in(vault.load(path))
        ]

    @mcp.tool()
    def search_notes(text: str) -> list[str]:
        """Find the titles of notes that contain a text.

        Args:
            text: Text to look for.
        """
        needle = text.lower()
        return [title for title, path in vault.all_notes() if needle in vault.load(path).lower()]

    @mcp.tool()
    def read_note(title: str) -> str:
        """Read a note.

        Args:
            title: Title of the note, for example "recipes/dal".
        """
        return vault.load(vault.existing_note(title))

    @mcp.tool()
    def write_note(title: str, text: str, tags: list[str] = []) -> str:
        """Write a note. A note with the same title is replaced.

        Args:
            title: Title of the note, for example "recipes/dal".
            text: Text of the note in Markdown.
            tags: Tags for the note.
        """
        header = f"tags: {', '.join(tags)}\n\n" if tags else ""
        vault.store(vault.note_file(title), header + text)
        return f"Wrote {title}"

    @mcp.tool()
    def append_to_note(title: str, text: str) -> str:
        """Add text to the end of a note.

        Args:
            title: Title of the note.
            text: Text to add on a new line.
        """
        path = vault.existing_note(title)
        current = vault.load(path).rstrip("\n")
        vault.store(path, f"{current}\n{text}\n")
        return f"Added {len(text)} characters to {title}"

    @mcp.tool()
    def delete_note(title: str) -> str:
        """Delete a note.

        Args:
            title: Title of the note.
        """
        vault.existing_note(title).unlink()
        return f"Deleted {title}"
