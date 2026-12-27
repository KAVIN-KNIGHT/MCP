"""Runs and inspects the examples found in the docstrings of a Python library."""
from __future__ import annotations

import ast
import asyncio
import re
import sys
from pathlib import Path
from typing import Annotated, Iterator, Union

from pydantic import Field

ModuleName = Annotated[str, Field(description="Module name as returned by list_modules")]
FunctionNode = Union[ast.FunctionDef, ast.AsyncFunctionDef]

MODULE_NAME = re.compile(r"[a-z_][a-z0-9_]*")
TIMED_OUT = 124
OUTCOMES = {0: "passed", TIMED_OUT: "timed out"}


class UnknownModule(ValueError):
    pass


class DocsService:
    def __init__(self, library: str | Path, python: str = sys.executable, time_limit: float = 45) -> None:
        self.library = Path(library).resolve()
        self.python = python
        self.time_limit = time_limit

    # tools

    async def list_modules(self) -> list[str]:
        return self._module_names()

    async def module_outline(self, module: ModuleName) -> list[str]:
        lines = []
        for function in self._functions(module):
            signature = f"{function.name}({', '.join(a.arg for a in function.args.args)})"
            doc = ast.get_docstring(function)
            lines.append(f"{signature}: {doc.splitlines()[0]}" if doc else signature)
        return lines

    async def missing_docstrings(self, module: ModuleName) -> list[str]:
        return [
            f"{function.name} (line {function.lineno})"
            for function in self._functions(module)
            if not function.name.startswith("_") and not ast.get_docstring(function)
        ]

    async def run_doctests(
        self,
        module: ModuleName,
        verbose: Annotated[bool, Field(description="Also print the examples that passed")] = False,
    ) -> str:
        status, output = await self._doctest(self._file_for(module), verbose)
        if status == 0:
            return output or f"{module}: all examples passed"
        return f"{module}: exit status {status}\n{output}"

    async def run_all_doctests(self) -> dict[str, str]:
        summary = {}
        for module in self._module_names():
            status, _ = await self._doctest(self._file_for(module))
            summary[module] = OUTCOMES.get(status, "failed")
        return summary

    # helpers

    async def _doctest(self, file: Path, verbose: bool = False) -> tuple[int, str]:
        flags = ["-v"] if verbose else []
        process = await asyncio.create_subprocess_exec(
            self.python, "-m", "doctest", *flags, str(file),
            cwd=self.library,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        try:
            output, _ = await asyncio.wait_for(process.communicate(), self.time_limit)
        except asyncio.TimeoutError:
            process.kill()
            await process.wait()
            return TIMED_OUT, f"gave up after {self.time_limit} seconds"
        return process.returncode, output.decode("utf-8", "replace")

    def _functions(self, module: str) -> Iterator[FunctionNode]:
        tree = ast.parse(self._file_for(module).read_text("utf-8"))
        return (node for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)))

    def _file_for(self, module: str) -> Path:
        if MODULE_NAME.fullmatch(module) is None:
            raise UnknownModule(f"{module!r} is not a module name")
        if module not in self._module_names():
            raise UnknownModule(f"the library has no module {module!r}")
        return self.library / f"{module}.py"

    def _module_names(self) -> list[str]:
        return sorted(file.stem for file in self.library.glob("*.py"))
