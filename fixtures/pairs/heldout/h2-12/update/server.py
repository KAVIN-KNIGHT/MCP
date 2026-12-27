"""Build history as MCP tools."""
import os
from pathlib import Path

from mcp.server.fastmcp import FastMCP

import tools
from store import BuildStore

mcp = FastMCP("build-history")
tools.register(mcp, BuildStore(Path(os.environ.get("BUILD_HISTORY", "history"))))

if __name__ == "__main__":
    mcp.run()
