from mcp.server.fastmcp import FastMCP

from notes import register_tools


def build_server() -> FastMCP:
    mcp = FastMCP("jotter")
    register_tools(mcp)
    return mcp


if __name__ == "__main__":
    build_server().run()
