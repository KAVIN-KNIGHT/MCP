"""One reader for each kind of page."""


def read_md(path) -> str:
    return path.read_text(encoding="utf-8")


def read_txt(path) -> str:
    return path.read_text(encoding="utf-8").strip()
