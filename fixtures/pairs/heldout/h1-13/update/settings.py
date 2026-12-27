from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class VaultSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="SNAPVAULT_")

    documents: Path = Path("data/documents")
    vault: Path = Path("data/vault")
    working_sets: tuple[str, ...] = ("scratch", "nightly")
    record_sets: tuple[str, ...] = ("yearly", "legal")
