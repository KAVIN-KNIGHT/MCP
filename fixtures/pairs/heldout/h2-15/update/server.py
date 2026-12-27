"""MCP front end of the test runner."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Annotated

from mcp.server.fastmcp import FastMCP
from pydantic import Field

from runner import TestRunner

TestModule = Annotated[str, Field(description="Dotted name of a test module, see list_test_modules")]


class TestServer:
    def __init__(self, runner: TestRunner) -> None:
        self.runner = runner
        self.mcp = FastMCP("test-runner")
        self.mcp.tool(name="list_test_modules")(self.list_test_modules)
        self.mcp.tool(name="run_test_module")(self.run_test_module)
        self.mcp.tool(name="time_test_module")(self.time_test_module)
        self.mcp.tool(name="show_test_module")(self.show_test_module)
        self.mcp.tool(name="last_failure")(self.last_failure)

    async def list_test_modules(self) -> list[str]:
        """List the test modules of the project."""
        return await self.runner.modules()

    async def run_test_module(
        self,
        module: TestModule,
        failfast: Annotated[bool, Field(description="Stop at the first failure")] = False,
    ) -> str:
        """Run one test module and return its report."""
        outcome = await self.runner.run(module, failfast)
        return f"{outcome.summary()}\n\n{outcome.output}"

    async def time_test_module(
        self,
        module: TestModule,
        rounds: Annotated[int, Field(description="How often to run it", ge=1, le=10)] = 3,
    ) -> str:
        """Run a test module several times and report how long it takes."""
        seconds = await self.runner.timings(module, rounds)
        average = sum(seconds) / len(seconds)
        return f"{module}: fastest {min(seconds):.2f}s, average {average:.2f}s, slowest {max(seconds):.2f}s"

    async def show_test_module(self, module: TestModule) -> str:
        """Return the source code of a test module."""
        return await self.runner.source(module)

    async def last_failure(self) -> str:
        """Return the report of the most recent failed run."""
        failed = [outcome for outcome in self.runner.outcomes if not outcome.ok]
        return failed[-1].output if failed else "no failed runs so far"


def main() -> None:
    project = Path(os.environ.get("TEST_PROJECT", "project"))
    TestServer(TestRunner(project)).mcp.run()


if __name__ == "__main__":
    main()
