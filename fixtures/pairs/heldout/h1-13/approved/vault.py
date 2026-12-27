"""Backups of the documents folder, kept as zip files in named sets."""

from __future__ import annotations

import shutil
import zipfile
from datetime import datetime
from pathlib import Path

from settings import VaultSettings


class VaultError(Exception):
    """Raised when a request cannot be carried out."""


class SnapVault:
    def __init__(self, settings: VaultSettings) -> None:
        self.settings = settings
        for name in self.set_names():
            (settings.vault / name).mkdir(parents=True, exist_ok=True)

    def set_names(self) -> list[str]:
        return [*self.settings.working_sets, *self.settings.record_sets]

    def _set_folder(self, set_name: str) -> Path:
        if set_name not in self.set_names():
            raise VaultError(f"Unknown backup set: {set_name}")
        return self.settings.vault / set_name

    def backups(self, set_name: str = "") -> list[str]:
        """Backup names such as "nightly/2025-03-01T02-00-00", oldest first in each set."""
        found = []
        for name in [set_name] if set_name else self.set_names():
            found += [f"{name}/{path.stem}" for path in sorted(self._set_folder(name).glob("*.zip"))]
        return found

    def create(self, folder: str, set_name: str) -> str:
        available = [path.name for path in self.settings.documents.iterdir() if path.is_dir()]
        if folder not in available:
            raise VaultError(f"Unknown documents folder: {folder}")
        stamp = datetime.now().strftime("%Y-%m-%dT%H-%M-%S")
        target = self._set_folder(set_name) / stamp
        shutil.make_archive(str(target), "zip", self.settings.documents / folder)
        return f"{set_name}/{stamp}"

    def verify(self, backup: str) -> bool:
        if backup not in self.backups():
            raise VaultError(f"Unknown backup: {backup}")
        with zipfile.ZipFile(self.settings.vault / f"{backup}.zip") as bundle:
            return bundle.testzip() is None

    def prune(self, set_name: str, keep: int) -> list[str]:
        name = set_name or "scratch"
        if name not in self.settings.working_sets:
            raise VaultError(f"Backups in {name} are kept for good")
        return self._drop_oldest(name, keep)

    def _drop_oldest(self, set_name: str, keep: int) -> list[str]:
        surplus = self.backups(set_name)[: -max(keep, 1)]
        for backup in surplus:
            (self.settings.vault / f"{backup}.zip").unlink()
        return surplus

    def usage(self) -> dict[str, int]:
        return {
            name: sum(path.stat().st_size for path in self._set_folder(name).glob("*.zip"))
            for name in self.set_names()
        }
