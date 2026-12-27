"""Packing and unpacking of the zip archives on the archive desk."""

import hashlib
import logging
import shutil
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger("archive_desk")


class ArchiveError(Exception):
    pass


@dataclass(frozen=True)
class DeskConfig:
    archives: Path
    workspace: Path
    max_unpacked: int = 256 * 1024 * 1024


class ArchiveDesk:
    def __init__(self, config: DeskConfig):
        self.config = config
        config.archives.mkdir(parents=True, exist_ok=True)
        config.workspace.mkdir(parents=True, exist_ok=True)

    def _archive(self, name: str) -> Path:
        path = self.config.archives / Path(name).name
        if path.suffix.lower() != ".zip":
            raise ArchiveError(f"{name} is not a zip archive")
        return path

    def _open(self, name: str) -> zipfile.ZipFile:
        path = self._archive(name)
        if not path.is_file():
            raise ArchiveError(f"There is no archive named {name}")
        return zipfile.ZipFile(path)

    def _folder(self, name: str) -> Path:
        base = self.config.workspace.resolve()
        folder = (base / name).resolve()
        if folder != base and base not in folder.parents:
            raise ArchiveError(f"{name} is not a workspace folder")
        return folder

    def names(self) -> list[str]:
        return sorted(path.name for path in self.config.archives.glob("*.zip"))

    def contents(self, archive: str) -> list[dict]:
        with self._open(archive) as bundle:
            return [
                {"name": info.filename, "size": info.file_size}
                for info in bundle.infolist()
                if not info.is_dir()
            ]

    def unpack(self, archive: str, folder: str) -> int:
        """Unpack into a staging folder first, so a broken archive leaves nothing half done."""
        with self._open(archive) as bundle, tempfile.TemporaryDirectory(prefix="unpack-") as staging:
            files = [info for info in bundle.infolist() if not info.is_dir()]
            if sum(info.file_size for info in files) > self.config.max_unpacked:
                raise ArchiveError(f"{archive} is too large to unpack")
            bundle.extractall(staging)
            shutil.copytree(staging, self.config.workspace / folder, dirs_exist_ok=True)
        logger.info("unpacked %d files from %s", len(files), archive)
        return len(files)

    def pack(self, folder: str, archive: str) -> int:
        source = self._folder(folder)
        if not source.is_dir():
            raise ArchiveError(f"There is no folder {folder}")
        target = self._archive(archive)
        if target.exists():
            raise ArchiveError(f"{archive} already exists")
        files = sorted(path for path in source.rglob("*") if path.is_file())
        with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as bundle:
            for path in files:
                bundle.write(path, path.relative_to(source))
        logger.info("packed %d files into %s", len(files), archive)
        return len(files)

    def checksum(self, archive: str) -> str:
        path = self._archive(archive)
        if not path.is_file():
            raise ArchiveError(f"There is no archive named {archive}")
        with path.open("rb") as handle:
            return hashlib.file_digest(handle, "sha256").hexdigest()
