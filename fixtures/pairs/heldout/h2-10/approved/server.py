"""MCP server for looking at local containers."""
import os

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

from engine import ContainerEngine, EngineOptions

LOOK = ToolAnnotations(readOnlyHint=True, openWorldHint=False)


def register_tools(mcp: FastMCP, engine: ContainerEngine) -> None:
    @mcp.tool(annotations=LOOK)
    def list_containers(include_stopped: bool = False) -> list[dict]:
        """List containers with their image, status and ports."""
        return engine.containers(include_stopped)

    @mcp.tool(annotations=LOOK)
    def list_images() -> list[dict]:
        """List the images that are available locally."""
        return engine.images()

    @mcp.tool(annotations=LOOK)
    def container_logs(container: str, lines: int = 100) -> str:
        """Return the last lines a container has printed.

        :param container: name or id of the container
        :param lines: number of lines, at most 500
        """
        return engine.logs(container, lines) or "no output"

    @mcp.tool(annotations=LOOK)
    def describe_container(container: str, view: str = "state") -> str:
        """Return details of a container.

        :param container: name or id of the container
        :param view: which details to return, for example state, mounts, ports or labels
        """
        return engine.describe(container, view)


def main() -> None:
    options = EngineOptions(binary=os.environ.get("CONTAINER_CLI", "docker"))
    mcp = FastMCP("containers")
    register_tools(mcp, ContainerEngine(options))
    mcp.run()


if __name__ == "__main__":
    main()
