"""The drafts folder and the site folder."""

from __future__ import annotations

import os
import re
from pathlib import Path

BASE = Path(os.environ.get("PRESSROOM_HOME", Path(__file__).parent / "data"))
DRAFTS = BASE / "drafts"
SITE = BASE / "site"

NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,60}")


def draft_path(name: str) -> Path:
    if not NAME.fullmatch(name):
        raise ValueError(f"{name!r} is not a draft name")
    return DRAFTS / f"{name}.md"


def names() -> list[str]:
    return sorted(path.stem for path in DRAFTS.glob("*.md"))


def read(name: str) -> str:
    path = draft_path(name)
    if not path.exists():
        raise ValueError(f"there is no draft {name!r}")
    return path.read_text(encoding="utf-8")


def write(name: str, text: str) -> None:
    DRAFTS.mkdir(parents=True, exist_ok=True)
    draft_path(name).write_text(text, encoding="utf-8")


def publish(name: str, content: str) -> Path:
    SITE.mkdir(parents=True, exist_ok=True)
    target = SITE / draft_path(name).with_suffix(".out").name
    target.write_text(content, encoding="utf-8")
    return target
