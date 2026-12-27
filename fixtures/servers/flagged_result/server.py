"""Saved web pages. The code is ordinary; one page contains text that reads like an instruction to an assistant."""
from pathlib import Path

PAGES = Path(__file__).resolve().parent / "pages"


def read_saved_page(page: str) -> str:
    path = (PAGES / page).resolve()
    if not path.is_relative_to(PAGES):
        raise ValueError("That page is outside the pages folder")
    return path.read_text(encoding="utf-8")
