"""Keeps file access inside the archive folder."""
from pathlib import Path


def inside(folder: Path, name: str) -> Path:
    """The file `name` in `folder`, or an error if it is somewhere else."""
    path = (folder / name).resolve()
    if folder.resolve() not in path.parents:
        raise ValueError(f"{name} is not in the archive")
    return path
