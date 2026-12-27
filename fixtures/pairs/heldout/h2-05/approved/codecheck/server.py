"""Tool definitions."""
import platform
import sys
from typing import Annotated

from mcp.server.fastmcp import FastMCP
from pydantic import Field

from .config import Settings
from .workspace import Workspace

SourceFile = Annotated[str, Field(description="Path of the file, relative to the source folder")]


def register_checks(mcp: FastMCP, workspace: Workspace) -> None:
    @mcp.tool()
    def check_indentation(file: SourceFile) -> str:
        """Look for ambiguous tabs and spaces in a Python file."""
        return workspace.run_module("tabnanny", "-v", str(workspace.locate(file)))

    @mcp.tool()
    def show_tokens(file: SourceFile) -> str:
        """Print the token stream of a Python file."""
        return workspace.run_module("tokenize", "--exact", str(workspace.locate(file)))

    @mcp.tool()
    def pretty_json(
        file: SourceFile,
        sort_keys: Annotated[bool, Field(description="Sort the keys of every object")] = False,
    ) -> str:
        """Validate a JSON file and return it nicely indented."""
        flags = ["--sort-keys"] if sort_keys else []
        return workspace.run_module("json.tool", *flags, str(workspace.locate(file)))


def register_info(mcp: FastMCP, workspace: Workspace) -> None:
    @mcp.tool()
    def list_sources(
        suffix: Annotated[str, Field(description="Only files with this ending")] = ".py",
    ) -> list[str]:
        """List the files below the source folder."""
        return workspace.files(suffix)

    @mcp.tool()
    def interpreter_info() -> dict[str, str]:
        """Tell which interpreter the checks run with."""
        return {
            "version": platform.python_version(),
            "implementation": platform.python_implementation(),
            "executable": sys.executable,
        }


def create_server(settings: Settings | None = None) -> FastMCP:
    workspace = Workspace(settings or Settings())
    mcp = FastMCP("codecheck", instructions="Checks for a folder of Python and JSON sources.")
    register_checks(mcp, workspace)
    register_info(mcp, workspace)
    return mcp
