"""Plain text for the terminal. Names, descriptions and code come from servers and are never printed as they are."""
import json
import re
import shlex
import shutil
import sys
import textwrap
import unicodedata
from collections.abc import Iterable, Sequence
from datetime import datetime

import typer

from plumbline.common.names import is_hidden, name_hints
from plumbline.store.ledger import WHOLE_SERVER

# Colours, cursor moves and the like. Longer sequences lose only their control characters, so no text can hide in them.
_ESCAPE = re.compile(r"(?:\x1b\[|\x9b)[0-?]*[ -/]*[@-~]")
_SAFE_IN_SHELL = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.@/:+-]*")
_COLOURS = {"BLOCK": typer.colors.RED, "REVIEW": typer.colors.YELLOW, "stopped": typer.colors.YELLOW, "denied": typer.colors.RED, "approved": typer.colors.GREEN, "carried": typer.colors.GREEN}


def clean(text: object, limit: int = 0) -> str:
    """One line without control characters, terminal sequences, and characters that are invisible or change direction."""
    text = _ESCAPE.sub("", str(text))
    text = "".join(" " if char.isspace() else "" if is_hidden(char) else char for char in text)
    text = " ".join(text.split())
    return f"{text[:limit - 1]}…" if limit and len(text) > limit else text


def name(text: object, limit: int = 60) -> str:
    """A name with a hint if it hides something or could pass for another one."""
    shown, hints = clean(text, limit) or "(no name)", name_hints(str(text))
    return f"{shown} [{'; '.join(hints)}]" if hints else shown


def say(text: str = "", *, err: bool = False) -> None:
    """Print one line. A character the terminal cannot show must not end the command."""
    encoding = getattr(sys.stderr if err else sys.stdout, "encoding", None) or "utf-8"
    typer.echo(text.encode(encoding, "backslashreplace").decode(encoding), err=err)


def say_json(value: object) -> None:
    """ASCII only, so control characters arrive as escapes."""
    typer.echo(json.dumps(value, indent=2))


def paragraph(text: str, indent: str = "") -> None:
    for line in textwrap.wrap(text, _columns(), initial_indent=indent, subsequent_indent=indent, break_on_hyphens=False) or [""]:
        say(line)


def table(head: Sequence[str], rows: Iterable[Sequence[object]]) -> None:
    """Columns as wide as needed. What does not fit wraps, the last column takes the rest of the line."""
    lines = [[clean(cell) for cell in row] for row in rows]
    widths = [min(max(_width(row[column]) for row in [head, *lines]), 40) for column in range(len(head) - 1)]
    widths.append(max(24, _columns() - sum(widths) - 2 * len(widths)))
    _row([typer.style(cell, bold=True) for cell in head], head, widths)
    for row in lines:
        wrapped = [textwrap.wrap(cell, width, break_on_hyphens=False) or [""] for cell, width in zip(row, widths)]
        for number in range(max(map(len, wrapped))):
            cells = [column[number] if number < len(column) else "" for column in wrapped]
            _row([typer.style(cell, fg=_COLOURS[cell]) if cell in _COLOURS else cell for cell in cells], cells, widths)


def _row(styled: Sequence[str], plain: Sequence[str], widths: Sequence[int]) -> None:
    # Colours have no width, so the padding is counted on the plain text.
    say("  ".join(cell + " " * (width - _width(text)) for cell, text, width in zip(styled, plain, widths)).rstrip())


def _width(text: str) -> int:
    return sum(0 if unicodedata.combining(char) else 2 if unicodedata.east_asian_width(char) in "WF" else 1 for char in text)


def _columns() -> int:
    return max(60, min(shutil.get_terminal_size((120, 24)).columns, 160))


def command(*parts: object) -> str:
    """A command to copy. A name that could mean something to the shell is not put into it."""
    def word(part: object) -> str:
        text = str(part)
        if text == WHOLE_SERVER:
            return f"'{WHOLE_SERVER}'"
        return text if _SAFE_IN_SHELL.fullmatch(text) or text.startswith("--") and text[2:].replace("-", "").isalpha() else "NAME"
    return " ".join(["plumbline", *map(word, parts)])


def path_option(option: str, path: object) -> str:
    """A path the user gave, quoted for the shell."""
    return f" {option} {shlex.quote(str(path))}"


def when(timestamp: str | None) -> str:
    """Local time, to the minute."""
    try:
        return datetime.fromisoformat(timestamp or "").astimezone().strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return clean(timestamp or "-", 20)


def count(number: int, thing: str) -> str:
    return f"{number:,} {thing}{'' if number == 1 else 's'}"


def listing(names: Iterable[str], limit: int = 6) -> str:
    names = [name(item) for item in names]
    return ", ".join(names[:limit]) + (f" and {len(names) - limit} more" if len(names) > limit else "")
