"""Settings of the Linden MCP server, taken from the environment."""

from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    url: str
    token: str
    timeout: float
    page_size: int

    @classmethod
    def load(cls) -> Settings:
        return cls(
            url=os.environ.get("LINDEN_URL", "https://linden.example.invalid/api/v2"),
            token=os.environ.get("LINDEN_TOKEN", ""),
            timeout=float(os.environ.get("LINDEN_TIMEOUT", "20")),
            page_size=int(os.environ.get("LINDEN_PAGE_SIZE", "25")),
        )
