"""Access to the INI files that describe the deployment profiles."""

from __future__ import annotations

from collections.abc import Iterator
from configparser import ConfigParser
from pathlib import Path


class ProfileError(LookupError):
    """A profile or section that does not exist."""


class ProfileStore:
    def __init__(self, folder: Path) -> None:
        self.folder = folder

    def names(self) -> list[str]:
        return sorted(path.stem for path in self.folder.glob("*.ini"))

    def path(self, profile: str) -> Path:
        if profile not in self.names():
            raise ProfileError(f"There is no profile {profile!r}.")
        return self.folder / f"{profile}.ini"

    def load(self, profile: str) -> ConfigParser:
        parser = ConfigParser(interpolation=None)
        with self.path(profile).open(encoding="utf-8") as handle:
            parser.read_file(handle)
        return parser

    def save(self, profile: str, parser: ConfigParser) -> None:
        with self.path(profile).open("w", encoding="utf-8") as handle:
            parser.write(handle)

    def section(self, profile: str, section: str) -> dict[str, str]:
        parser = self.load(profile)
        if not parser.has_section(section):
            raise ProfileError(f"Profile {profile!r} has no section {section!r}.")
        return dict(parser[section])

    def setting(self, profile: str, section: str, option: str, default: str) -> str:
        parser = self.load(profile)
        if not parser.has_option(section, option):
            parser.read_dict({section: {option: default}})
            self.save(profile, parser)
        return parser.get(section, option)

    def settings(self, profile: str) -> Iterator[tuple[str, str]]:
        """Yield every setting of a profile as ("section.option", value)."""
        parser = self.load(profile)
        for section in parser.sections():
            for option, value in parser.items(section):
                yield f"{section}.{option}", value
