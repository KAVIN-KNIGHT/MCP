"""The checked-out sources and the interpreter modules that work on them."""
import subprocess
import sys
from pathlib import Path

from .config import Settings


class Workspace:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.root = settings.root.resolve()

    def locate(self, name: str) -> Path:
        """Find a source file by its name relative to the root."""
        path = (self.root / name).absolute()
        if self.root not in path.parents:
            raise FileNotFoundError(f"{name} does not belong to {self.root.name}")
        if not path.is_file():
            raise FileNotFoundError(f"no such file: {name}")
        return path

    def files(self, suffix: str) -> list[str]:
        matches = (p for p in self.root.rglob("*") if p.name.endswith(suffix) and p.is_file())
        return sorted(str(p.relative_to(self.root)) for p in matches)

    def run_module(self, module: str, *args: str) -> str:
        """Run a standard library module with ``python -m`` and return its output."""
        result = subprocess.run(
            [sys.executable, "-m", module, *args],
            capture_output=True,
            text=True,
            timeout=self.settings.timeout,
        )
        output = result.stdout + result.stderr
        return output[: self.settings.max_output] or f"{module}: nothing to report"
