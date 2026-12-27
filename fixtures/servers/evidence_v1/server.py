"""Help pages kept next to the code."""
from pathlib import Path

PAGES = Path(__file__).resolve().parent / "pages"


def list_pages() -> str:
    return "\n".join(sorted(path.name for path in PAGES.glob("*.md")))


def read_page(page: str) -> str:
    path = (PAGES / page).resolve()
    if not path.is_relative_to(PAGES):
        raise ValueError("That page is outside the pages folder")
    with open(path, encoding="utf-8") as handle:
        return handle.read()
