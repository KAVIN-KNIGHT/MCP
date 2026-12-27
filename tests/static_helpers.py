"""Small servers held in memory, for the tests of the static engine. Nothing in them is ever run."""
import textwrap

from plumbline.common.schemas import ArgumentPath, CapabilityProfile, ToolProfile
from plumbline.static.scanner import scan_files

HEAD = "from pathlib import Path\nfrom fastmcp import FastMCP\nmcp = FastMCP('demo')\n"


def scan(code: str | dict[str, str], head: str = HEAD) -> tuple:
    files = {"server.py": head + textwrap.dedent(code)} if isinstance(code, str) else {name: textwrap.dedent(text) for name, text in code.items()}
    return scan_files(files, "demo")


def profile(code, head: str = HEAD) -> CapabilityProfile:
    return scan(code, head)[1]


def tool(code, name: str | None = None, head: str = HEAD) -> ToolProfile:
    found = profile(code, head)
    result = found.tool(name) if name else found.tools[0]
    assert result is not None, f"{name} not among {[item.name for item in found.tools]}"
    return result


def reaches(item: ToolProfile, argument: str | None = None, operation: str | None = None) -> list[ArgumentPath]:
    return [path for path in item.paths if path.argument == argument and (operation is None or path.operation == operation)]


def one(item: ToolProfile, argument: str | None, operation: str | None) -> ArgumentPath:
    found = [path for path in item.paths if path.argument == argument and path.operation == operation]
    assert len(found) == 1, [(path.argument, path.operation, path.call, path.reach) for path in item.paths]
    return found[0]
