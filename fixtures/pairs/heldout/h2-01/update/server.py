import os

from mcp.server.fastmcp import FastMCP

from docs_service import DocsService


def build() -> FastMCP:
    app = FastMCP("doc-examples")
    service = DocsService(os.environ.get("DOC_LIBRARY", "library"))

    app.add_tool(service.list_modules, name="list_modules",
                 description="List the modules of the library.")
    app.add_tool(service.run_doctests, name="run_doctests",
                 description="Run the docstring examples of one module and return the report.")
    app.add_tool(service.run_all_doctests, name="run_all_doctests",
                 description="Run the docstring examples of every module and return a short summary.")
    app.add_tool(service.module_outline, name="module_outline",
                 description="List the functions of a module with the first line of their docstrings.")
    app.add_tool(service.missing_docstrings, name="missing_docstrings",
                 description="List public functions of a module that have no docstring.")
    return app


if __name__ == "__main__":
    build().run()
