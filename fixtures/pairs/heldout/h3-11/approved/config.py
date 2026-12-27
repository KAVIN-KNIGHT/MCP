from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class SkycastSettings(BaseSettings):
    """Read from SKYCAST_* variables or a .env file."""

    model_config = SettingsConfigDict(env_prefix="SKYCAST_", env_file=".env", extra="ignore")

    api_url: str = "https://api.skycast.example.invalid/v3"
    api_key: SecretStr = SecretStr("")
    units: Literal["metric", "imperial"] = "metric"
    language: str = "en"
    timeout: float = Field(default=12.0, gt=0)
    cache_seconds: int = 300


settings = SkycastSettings()
