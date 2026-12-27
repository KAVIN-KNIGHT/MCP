from __future__ import annotations

import argparse
from pathlib import Path

from mcp.server.fastmcp import FastMCP

import tools
from store import ProfileStore


def main() -> None:
    parser = argparse.ArgumentParser(description="MCP server for deployment profiles")
    parser.add_argument("--profiles", type=Path, default=Path("data/profiles"), help="folder with the .ini files")
    options = parser.parse_args()

    mcp = FastMCP("profiles")
    tools.register(mcp, ProfileStore(options.profiles))
    mcp.run()


if __name__ == "__main__":
    main()
