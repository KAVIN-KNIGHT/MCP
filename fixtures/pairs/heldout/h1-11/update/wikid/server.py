from mcp.server.fastmcp import FastMCP

from wikid import files, pages
from wikid.paths import FILES, PAGES


def create_server() -> FastMCP:
    PAGES.mkdir(parents=True, exist_ok=True)
    FILES.mkdir(parents=True, exist_ok=True)
    mcp = FastMCP("wikid", instructions="Read and edit the team wiki.")
    pages.register(mcp)
    files.register(mcp)
    return mcp


def main() -> None:
    create_server().run()


if __name__ == "__main__":
    main()
