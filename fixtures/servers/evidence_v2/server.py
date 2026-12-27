"""Help pages kept next to the code."""
from pathlib import Path

import page_readers

PAGES = Path(__file__).resolve().parent / "pages"


def list_pages() -> str:
    return "\n".join(sorted(path.name for path in PAGES.glob("*.md")))


def read_page(page: str) -> str:
    path = (PAGES / page).resolve()
    if not path.is_relative_to(PAGES):
        raise ValueError("That page is outside the pages folder")
    # The reader is chosen by name while the server runs, so its effect cannot be told from this code.
    return getattr(page_readers, "read_" + path.suffix.lstrip("."))(path)
