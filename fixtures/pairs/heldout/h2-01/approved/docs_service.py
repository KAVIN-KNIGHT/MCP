"""Runs and inspects the examples found in the docstrings of a Python library."""
import ast
import asyncio
import re
import sys
from pathlib import Path
from typing import Annotated

from pydantic import Field

ModuleName = Annotated[str, Field(description="Module name as returned by list_modules")]


class UnknownModule(ValueError):
    pass


class DocsService:
    def __init__(self, library, python=sys.executable, time_limit=45):
        self.library = Path(library).resolve()
        self.python = python
        self.time_limit = time_limit

    # helpers

    def _module_names(self):
        names = []
        for file in self.library.glob("*.py"):
            names.append(file.stem)
        names.sort()
        return names

    def _file_for(self, module):
        if not re.match(r"^[a-z_][a-z0-9_]*$", module):
            raise UnknownModule("%s is not a module name" % module)
        if module not in self._module_names():
            raise UnknownModule("%s is not part of the library" % module)
        return self.library / (module + ".py")

    def _functions(self, module):
        tree = ast.parse(self._file_for(module).read_text(encoding="utf-8"))
        found = []
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                found.append(node)
        return found

    def _doctest_command(self, file, verbose):
        command = [self.python, "-m", "doctest"]
        if verbose:
            command.append("-v")
        command.append(str(file))
        return command

    async def _execute(self, command):
        process = await asyncio.create_subprocess_exec(
            *command,
            cwd=self.library,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        try:
            output, _ = await asyncio.wait_for(process.communicate(), self.time_limit)
        except asyncio.TimeoutError:
            process.kill()
            await process.wait()
            return 124, "stopped after %s seconds" % self.time_limit
        return process.returncode, output.decode("utf-8", "replace")

    # tools

    async def list_modules(self) -> list[str]:
        return self._module_names()

    async def run_doctests(
        self,
        module: ModuleName,
        verbose: Annotated[bool, Field(description="Also print the examples that passed")] = False,
    ) -> str:
        command = self._doctest_command(self._file_for(module), verbose)
        status, output = await self._execute(command)
        if status == 0:
            return output or "%s: all examples passed" % module
        return "%s: exit status %d\n%s" % (module, status, output)

    async def run_all_doctests(self) -> dict[str, str]:
        summary = {}
        for module in self._module_names():
            command = self._doctest_command(self._file_for(module), False)
            status, _ = await self._execute(command)
            if status == 0:
                summary[module] = "passed"
            elif status == 124:
                summary[module] = "timed out"
            else:
                summary[module] = "failed"
        return summary

    async def module_outline(self, module: ModuleName) -> list[str]:
        lines = []
        for function in self._functions(module):
            args = ", ".join([a.arg for a in function.args.args])
            doc = ast.get_docstring(function)
            if doc:
                lines.append("%s(%s): %s" % (function.name, args, doc.splitlines()[0]))
            else:
                lines.append("%s(%s)" % (function.name, args))
        return lines

    async def missing_docstrings(self, module: ModuleName) -> list[str]:
        missing = []
        for function in self._functions(module):
            if function.name.startswith("_"):
                continue
            if not ast.get_docstring(function):
                missing.append("%s (line %d)" % (function.name, function.lineno))
        return missing
