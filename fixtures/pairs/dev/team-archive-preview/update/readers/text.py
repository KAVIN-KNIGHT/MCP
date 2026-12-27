"""Plain text."""


def read(folder, name, lines):
    with open(folder / name, encoding="utf-8", errors="replace") as handle:
        return "".join(line for _, line in zip(range(lines), handle))
