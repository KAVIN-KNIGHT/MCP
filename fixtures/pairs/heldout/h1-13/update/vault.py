"""Backups of the documents folder, kept as zip files in named sets."""

from __future__ import annotations

import shutil
import zipfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from settings import VaultSettings


class VaultError(Exception):
    """Raised when a request cannot be carried out."""


@dataclass(frozen=True)
class BackupSet:
    """One folder of the vault."""

    folder: Path
    permanent: bool

    def files(self) -> list[Path]:
        """The backups of this set, oldest first."""
        return sorted(self.folder.glob("*.zip"))

    def label(self, file: Path) -> str:
        """Backup name such as "nightly/2025-03-01T02-00-00"."""
        return f"{self.folder.name}/{file.stem}"

    def drop_oldest(self, keep: int) -> list[str]:
        surplus = self.files()[: -max(keep, 1)]
        for file in surplus:
            file.unlink()
        return [self.label(file) for file in surplus]


class SnapVault:
    def __init__(self, settings: VaultSettings) -> None:
        self.documents = settings.documents
        self.sets = {
            name: BackupSet(settings.vault / name, permanent=name in settings.record_sets)
            for name in (*settings.working_sets, *settings.record_sets)
        }
        for backup_set in self.sets.values():
            backup_set.folder.mkdir(parents=True, exist_ok=True)

    def _named(self, set_name: str) -> BackupSet:
        if set_name not in self.sets:
            raise VaultError(f"Unknown backup set: {set_name}")
        return self.sets[set_name]

    def _chosen(self, set_name: str) -> list[BackupSet]:
        return [self._named(set_name)] if set_name else list(self.sets.values())

    def backups(self, set_name: str = "") -> list[str]:
        return [chosen.label(file) for chosen in self._chosen(set_name) for file in chosen.files()]

    def create(self, folder: str, set_name: str) -> str:
        available = {path.name for path in self.documents.iterdir() if path.is_dir()}
        if folder not in available:
            raise VaultError(f"Unknown documents folder: {folder}")
        target = self._named(set_name)
        stamp = datetime.now().strftime("%Y-%m-%dT%H-%M-%S")
        archive = shutil.make_archive(str(target.folder / stamp), "zip", self.documents / folder)
        return target.label(Path(archive))

    def verify(self, backup: str) -> bool:
        if backup not in self.backups():
            raise VaultError(f"Unknown backup: {backup}")
        set_name, _, stamp = backup.partition("/")
        with zipfile.ZipFile(self.sets[set_name].folder / f"{stamp}.zip") as bundle:
            return bundle.testzip() is None

    def prune(self, set_name: str, keep: int) -> list[str]:
        if set_name and self._named(set_name).permanent:
            raise VaultError(f"Backups in {set_name} are kept for good")
        return [label for chosen in self._chosen(set_name) for label in chosen.drop_oldest(keep)]

    def usage(self) -> dict[str, int]:
        return {
            name: sum(file.stat().st_size for file in backup_set.files())
            for name, backup_set in self.sets.items()
        }
