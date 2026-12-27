"""Beacon on-call server for MCP."""

from __future__ import annotations

import argparse
import os

from mcp.server.fastmcp import FastMCP

from alert_tools import register_alert_tools
from pager import PagerClient


def build() -> FastMCP:
    pager = PagerClient(
        url=os.environ.get("BEACON_URL", "https://beacon.example.invalid/api/v1").rstrip("/"),
        token=os.environ.get("BEACON_TOKEN", ""),
        home_service=os.environ.get("BEACON_HOME_SERVICE", "checkout"),
    )
    mcp = FastMCP("beacon")
    register_alert_tools(mcp, pager)
    return mcp


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--transport", choices=["stdio", "streamable-http"], default="stdio")
    options = parser.parse_args()
    build().run(transport=options.transport)


if __name__ == "__main__":
    main()
