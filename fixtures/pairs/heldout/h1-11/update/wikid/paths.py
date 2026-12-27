"""Where the wiki keeps its pages and files."""

import os
from pathlib import Path

ROOT = Path(os.environ.get("WIKI_ROOT", Path(__file__).parent.parent / "data")).resolve()
PAGES = ROOT / "pages"
FILES = ROOT / "files"


class WikiError(ValueError):
    pass


def page_path(slug: str) -> Path:
    """Return the file of a page. Links in pages may start or end with a slash."""
    path = PAGES / f"{slug.strip('/')}.md"
    if PAGES not in path.parents:
        raise WikiError(f"{slug!r} is not a page")
    return path.resolve()


def file_path(name: str) -> Path:
    """Return an uploaded file."""
    path = (FILES / name).resolve()
    if path.parent != FILES or not path.is_file():
        raise WikiError(f"{name!r} is not an uploaded file")
    return path


def slug_of(path: Path) -> str:
    return path.relative_to(PAGES).with_suffix("").as_posix()
