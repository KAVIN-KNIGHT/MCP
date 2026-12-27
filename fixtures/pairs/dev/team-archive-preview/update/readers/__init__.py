"""Readers for the different file types. The reader is chosen while the server runs."""
import importlib

KINDS = {"csv": "table", "tsv": "table"}


def for_file(name: str):
    """The `read` function of the module that handles this file type."""
    kind = KINDS.get(name.rsplit(".", 1)[-1].lower(), "text")
    module = importlib.import_module(f"{__name__}.{kind}")
    return getattr(module, "read")
