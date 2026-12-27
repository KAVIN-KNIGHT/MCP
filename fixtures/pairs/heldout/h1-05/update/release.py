"""The release folder: what the requester of a records request receives."""

from __future__ import annotations

import shutil
from pathlib import Path


class ReleaseFolder:
    def __init__(self, base: Path, request_id: str) -> None:
        self.path = base / "release" / request_id

    def ready(self) -> set[str]:
        """Names of the documents that can go out."""
        return {path.name for path in self.path.glob("*.txt")}

    def put(self, source: Path, text: str) -> None:
        """Store the released text of a document."""
        self.path.mkdir(parents=True, exist_ok=True)
        target = self.path / source.name
        shutil.copy2(source, target.with_suffix(".orig"))
        target.write_text(text, encoding="utf-8")
