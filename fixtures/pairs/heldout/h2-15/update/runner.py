"""Finds and runs the unittest modules of a project."""

from __future__ import annotations

import asyncio
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

RESULT_LINE = re.compile(r"^Ran (\d+) tests? in", re.MULTILINE)


@dataclass
class Outcome:
    module: str
    ok: bool
    tests: int
    seconds: float
    output: str = field(repr=False)

    def summary(self) -> str:
        word = "passed" if self.ok else "FAILED"
        return f"{self.module}: {word}, {self.tests} tests in {self.seconds:.2f}s"


class TestRunner:
    def __init__(self, project: Path, time_limit: float = 120) -> None:
        self.project = project.resolve()
        self.time_limit = time_limit
        self.outcomes: list[Outcome] = []

    async def modules(self) -> list[str]:
        """Dotted names of all test modules below the tests folder."""
        return await asyncio.to_thread(self._scan)

    def _scan(self) -> list[str]:
        files = sorted((self.project / "tests").rglob("test_*.py"))
        return [".".join(f.relative_to(self.project).with_suffix("").parts) for f in files]

    async def require(self, module: str) -> None:
        if module not in await self.modules():
            raise LookupError(f"{module} is not a test module of this project")

    async def run(self, module: str, failfast: bool) -> Outcome:
        await self.require(module)
        flags = ["--failfast"] if failfast else []
        outcome = await self._unittest(module, *flags)
        self.outcomes.append(outcome)
        return outcome

    async def timings(self, module: str, rounds: int) -> list[float]:
        """Durations of several runs of the same module."""
        self.require(module)
        return [(await self._unittest(module)).seconds for _ in range(rounds)]

    async def source(self, module: str) -> str:
        await self.require(module)
        file = self.project.joinpath(*module.split(".")).with_suffix(".py")
        return file.read_text(encoding="utf-8")

    async def _unittest(self, module: str, *flags: str) -> Outcome:
        started = time.perf_counter()
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "unittest", *flags, module,
            cwd=self.project,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        try:
            raw, _ = await asyncio.wait_for(process.communicate(), self.time_limit)
        except asyncio.TimeoutError:
            process.kill()
            await process.wait()
            raw = b"time limit reached"
        output = raw.decode(errors="replace")
        count = RESULT_LINE.search(output)
        return Outcome(
            module=module,
            ok=process.returncode == 0,
            tests=int(count.group(1)) if count else 0,
            seconds=time.perf_counter() - started,
            output=output[-6000:],
        )
