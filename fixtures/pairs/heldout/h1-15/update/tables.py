"""Reads the CSV tables that the finance system exports every night."""

import csv
import os
from collections import Counter
from contextlib import contextmanager
from itertools import islice
from pathlib import Path

TABLES = Path(os.getenv("SHEETPEEK_TABLES", "data/tables"))
CHUNK_ROWS = 200


class TableError(Exception):
    pass


def table_names():
    return sorted(p.stem for p in TABLES.glob("*.csv"))


@contextmanager
def rows_of(table):
    if table not in table_names():
        raise TableError(f"unknown table: {table}")
    with open(TABLES / f"{table}.csv", newline="", encoding="utf-8-sig") as fh:
        yield csv.DictReader(fh)


def check_column(rows, column):
    if column not in (rows.fieldnames or []):
        raise TableError(f"unknown column: {column}")


def take(rows, limit):
    taken = []
    while chunk := list(islice(rows, max(0, min(limit - len(taken), CHUNK_ROWS)))):
        taken += chunk
    return taken


def columns(table):
    with rows_of(table) as rows:
        return list(rows.fieldnames or [])


def head(table, limit):
    with rows_of(table) as rows:
        return take(rows, limit)


def matching(table, column, value, limit):
    with rows_of(table) as rows:
        check_column(rows, column)
        return take((row for row in rows if row[column] == value), limit)


def summary(table, column):
    with rows_of(table) as rows:
        check_column(rows, column)
        values = Counter(row[column] for row in rows)
    return {
        "rows": sum(values.values()),
        "distinct": len(values),
        "most_common": dict(values.most_common(5)),
    }
