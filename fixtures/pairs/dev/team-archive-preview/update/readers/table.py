"""Comma or tab separated tables, shown with aligned columns."""
import csv


def read(folder, name, lines):
    with open(folder / name, encoding="utf-8", errors="replace", newline="") as handle:
        rows = [row for _, row in zip(range(lines), csv.reader(handle, delimiter="\t" if name.endswith(".tsv") else ","))]
    return "\n".join("  ".join(cell.ljust(12) for cell in row).rstrip() for row in rows)
