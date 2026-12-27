"""Subtitle deck: look through and retime SRT files."""

import asyncio
import os
import re
from pathlib import Path

from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp.types import TextContent, Tool

STAMP = r"(\d{2}):(\d{2}):(\d{2}),(\d{3})"
FILE_ARG = {"type": "string", "description": "Subtitle file, as shown by list_subtitles."}


def to_ms(h, m, s, ms):
    return int(h) * 3600000 + int(m) * 60000 + int(s) * 1000 + int(ms)


def to_stamp(total):
    total = max(total, 0)
    h = total // 3600000
    m = total % 3600000 // 60000
    s = total % 60000 // 1000
    return "%02d:%02d:%02d,%03d" % (h, m, s, total % 1000)


class SubtitleDeck:
    MAX_CUES = 300

    def __init__(self, folder):
        self.folder = Path(folder).resolve()

    def _path(self, name):
        p = (self.folder / name).resolve()
        if p.parent != self.folder or p.suffix != ".srt" or not p.is_file():
            raise ValueError("No such subtitle file: %s" % name)
        return p

    def _cues(self, name):
        cues = []
        text = self._path(name).read_text(encoding="utf-8-sig")
        for block in re.split(r"\n\s*\n", text.replace("\r\n", "\n").strip()):
            lines = block.split("\n")
            if len(lines) < 2:
                continue
            m = re.match(STAMP + r"\s*-->\s*" + STAMP, lines[1])
            if not m:
                continue
            g = m.groups()
            cues.append({"start": to_ms(*g[:4]), "end": to_ms(*g[4:]), "text": "\n".join(lines[2:])})
        return cues

    def _show(self, number, cue):
        return "%d  %s  %s" % (number, to_stamp(cue["start"]), cue["text"].replace("\n", " / "))

    def list_subtitles(self):
        return "\n".join(sorted(p.name for p in self.folder.iterdir() if p.suffix == ".srt"))

    def read_cues(self, file, first=1, count=50):
        cues = self._cues(file)
        start = max(first, 1) - 1
        stop = start + min(max(count, 1), self.MAX_CUES)
        out = []
        for i in range(start, min(stop, len(cues))):
            out.append(self._show(i + 1, cues[i]))
        return "\n".join(out)

    def find_line(self, file, text):
        out = []
        for i, cue in enumerate(self._cues(file)):
            if text.lower() in cue["text"].lower():
                out.append(self._show(i + 1, cue))
        return "\n".join(out[:self.MAX_CUES])

    def subtitle_stats(self, file):
        cues = self._cues(file)
        words = 0
        for cue in cues:
            words += len(cue["text"].split())
        end = cues[-1]["end"] if cues else 0
        return "%d cues, %d words, ends at %s" % (len(cues), words, to_stamp(end))

    def shift_subtitles(self, file, milliseconds):
        source = self._path(file)
        out = []
        for i, cue in enumerate(self._cues(file)):
            start = to_stamp(cue["start"] + milliseconds)
            end = to_stamp(cue["end"] + milliseconds)
            out.append("%d\n%s --> %s\n%s\n" % (i + 1, start, end, cue["text"]))
        target = source.with_name(source.stem + ".shifted.srt")
        target.write_text("\n".join(out), encoding="utf-8")
        return "Wrote %s with %d cues" % (target.name, len(out))


deck = SubtitleDeck(os.environ.get("SUBDECK_DIR", "data/subtitles"))
app = Server("subdeck")


@app.list_tools()
async def list_tools():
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
async def call_tool(name, arguments):
    if name == "list_subtitles":
        result = deck.list_subtitles()
    elif name == "read_cues":
        result = deck.read_cues(arguments["file"], arguments.get("first", 1), arguments.get("count", 50))
    elif name == "find_line":
        result = deck.find_line(arguments["file"], arguments["text"])
    elif name == "subtitle_stats":
        result = deck.subtitle_stats(arguments["file"])
    elif name == "shift_subtitles":
        result = deck.shift_subtitles(arguments["file"], arguments["milliseconds"])
    else:
        raise ValueError("Unknown tool: %s" % name)
    return [TextContent(type="text", text=result or "Nothing found.")]


async def main():
    async with stdio_server() as (read, write):
        await app.run(read, write, app.create_initialization_options())


if __name__ == "__main__":
    asyncio.run(main())
