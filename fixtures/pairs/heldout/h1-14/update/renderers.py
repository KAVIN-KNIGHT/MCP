"""Turns Markdown drafts into the formats we publish."""

from __future__ import annotations

import html
import re
import sys
from importlib import import_module
from typing import Callable

HEADING = re.compile(r"^(#{1,6})\s+(.*)$")


def render_html(text: str) -> str:
    blocks = []
    for block in re.split(r"\n\s*\n", text.strip()):
        heading = HEADING.match(block)
        if heading:
            level = len(heading[1])
            blocks.append(f"<h{level}>{html.escape(heading[2])}</h{level}>")
        else:
            blocks.append(f"<p>{html.escape(block)}</p>")
    return "\n".join(blocks)


def render_text(text: str) -> str:
    lines = (HEADING.sub(lambda m: m[2].upper(), line) for line in text.splitlines())
    return "\n".join(re.sub(r"[*_`]", "", line) for line in lines)


def render_outline(text: str) -> str:
    headings = filter(None, map(HEADING.match, text.splitlines()))
    return "\n".join("  " * (len(h[1]) - 1) + h[2] for h in headings)


def find_renderer(name: str) -> Callable[[str], str]:
    package, _, function = name.rpartition(".")
    module = import_module(package) if package else sys.modules[__name__]
    try:
        return getattr(module, function if package else f"render_{function}")
    except AttributeError:
        raise ValueError(f"unknown format {name!r}") from None
