"""Settings of the server, read from CODECHECK_* environment variables."""
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="CODECHECK_")

    root: Path = Path("sources")
    timeout: float = Field(default=20.0, gt=0, le=120)
    max_output: int = Field(default=12_000, ge=1_000)
