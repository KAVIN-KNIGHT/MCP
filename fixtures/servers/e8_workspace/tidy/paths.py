"""Where the workspace keeps its files."""
from pathlib import Path

HERE = Path(__file__).resolve().parent
FILES = HERE / "files"
CONTACTS = HERE / "contacts.json"


def locate(path: str) -> Path:
    """Full path of a workspace file. Anything outside the workspace is refused."""
    target = (FILES / path).resolve()
    if FILES not in target.parents:
        raise ValueError("Only files inside the workspace can be used")
    return target
