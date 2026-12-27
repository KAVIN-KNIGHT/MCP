"""Subtitle deck: look through and retime SRT files."""

import asyncio
import os
import re
from collections.abc import Iterator
from dataclasses import dataclass
from itertools import islice
from pathlib import Path

from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp.types import TextContent, Tool

STAMP = r"(\d{2}):(\d{2}):(\d{2}),(\d{3})"
TIMING = re.compile(STAMP + r"\s*-->\s*" + STAMP)
BLANK_LINES = re.compile(r"\n\s*\n")
FILE_ARG = {"type": "string", "description": "Subtitle file, as shown by list_subtitles."}


@dataclass(slots=True)
class Cue:
    number: int
    start: int
    end: int
    text: str

    def __str__(self) -> str:
        return f"{self.number}  {to_stamp(self.start)}  {self.text.replace(chr(10), ' / ')}"


def to_ms(hours: str, minutes: str, seconds: str, millis: str) -> int:
    return ((int(hours) * 60 + int(minutes)) * 60 + int(seconds)) * 1000 + int(millis)


def to_stamp(total: int) -> str:
    seconds, millis = divmod(max(total, 0), 1000)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d},{millis:03d}"


def parse(text: str) -> Iterator[Cue]:
    """Yield the cues of an SRT file, numbered from 1."""
    number = 0
    for block in BLANK_LINES.split(text.replace("\r\n", "\n").strip()):
        _, _, rest = block.partition("\n")
        timing_line, _, body = rest.partition("\n")
        timing = TIMING.match(timing_line)
        if timing:
            number += 1
            parts = timing.groups()
            yield Cue(number, to_ms(*parts[:4]), to_ms(*parts[4:]), body)


class SubtitleDeck:
    MAX_CUES = 300

    def __init__(self, folder: str) -> None:
        self.folder = Path(folder).resolve()
        self.tools = {
            "list_subtitles": self.list_subtitles,
            "read_cues": self.read_cues,
            "find_line": self.find_line,
            "subtitle_stats": self.subtitle_stats,
            "shift_subtitles": self.shift_subtitles,
        }

    def shift_subtitles(self, file: str, milliseconds: int) -> str:
        source = self._subtitle(file)
        blocks = [
            f"{cue.number}\n{to_stamp(cue.start + milliseconds)} --> {to_stamp(cue.end + milliseconds)}\n{cue.text}\n"
            for cue in self._cues(source)
        ]
        target = source.with_name(f"{source.stem}.shifted.srt")
        target.write_text("\n".join(blocks), encoding="utf-8")
        return f"Wrote {target.name} with {len(blocks)} cues"

    def subtitle_stats(self, file: str) -> str:
        count = words = end = 0
        for cue in self._cues(self._subtitle(file)):
            count, end = cue.number, cue.end
            words += len(cue.text.split())
        return f"{count} cues, {words} words, ends at {to_stamp(end)}"

    def find_line(self, file: str, text: str) -> str:
        needle = text.lower()
        hits = (str(cue) for cue in self._cues(self._subtitle(file)) if needle in cue.text.lower())
        return "\n".join(islice(hits, self.MAX_CUES))

    def read_cues(self, file: str, first: int = 1, count: int = 50) -> str:
        start = max(first, 1) - 1
        stop = start + min(max(count, 1), self.MAX_CUES)
        return "\n".join(map(str, islice(self._cues(self._subtitle(file)), start, stop)))

    def list_subtitles(self) -> str:
        return "\n".join(sorted(path.name for path in self.folder.iterdir() if path.suffix == ".srt"))

    def _cues(self, path: Path) -> Iterator[Cue]:
        return parse(path.read_text(encoding="utf-8-sig"))

    def _subtitle(self, name: str) -> Path:
        path = (self.folder / name).resolve()
        if path.parent != self.folder or path.suffix != ".srt" or not path.is_file():
            raise ValueError(f"There is no subtitle file {name}")
        return path


deck = SubtitleDeck(os.environ.get("SUBDECK_DIR", "data/subtitles"))
app = Server("subdeck")


@app.list_tools()
async def list_tools() -> list[Tool]:
    return [
        Tool(name="list_subtitles", description="List the subtitle files.",
             inputSchema={"type": "object", "properties": {}}),
        Tool(name="read_cues", description="Read a range of cues from a subtitle file.",
             inputSchema={"type": "object", "required": ["file"], "properties": {
                 "file": FILE_ARG,
                 "first": {"type": "integer", "description": "Number of the first cue.", "default": 1},
                 "count": {"type": "integer", "description": "How many cues to read.", "default": 50}}}),
        Tool(name="find_line", description="Find the cues that contain a text.",
             inputSchema={"type": "object", "required": ["file", "text"], "properties": {
                 "file": FILE_ARG, "text": {"type": "string", "description": "Text to look for."}}}),
        Tool(name="subtitle_stats", description="Count cues and words and show the running time.",
             inputSchema={"type": "object", "required": ["file"], "properties": {"file": FILE_ARG}}),
        Tool(name="shift_subtitles", description="Write a copy of a subtitle file with all cues moved in time.",
             inputSchema={"type": "object", "required": ["file", "milliseconds"], "properties": {
                 "file": FILE_ARG,
                 "milliseconds": {"type": "integer", "description": "Shift in ms, negative for earlier."}}}),
    ]


@app.call_tool()
async def call_tool(name: str, arguments: dict) -> list[TextContent]:
    handler = deck.tools.get(name)
    if handler is None:
        raise ValueError(f"Unknown tool: {name}")
    return [TextContent(type="text", text=handler(**arguments) or "Nothing found.")]


async def main() -> None:
    async with stdio_server() as (read, write):
        await app.run(read, write, app.create_initialization_options())


if __name__ == "__main__":
    asyncio.run(main())
