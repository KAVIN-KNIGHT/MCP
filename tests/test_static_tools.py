"""Finding tools the way servers really register them, and separating tools that share one entry point."""
import pytest

from static_helpers import profile, scan, tool

LOW = "from mcp.server import Server\nfrom mcp.types import Tool, TextContent\nserver = Server('demo')\n"


def names(code, head=None):
    return sorted(item.name for item in (profile(code) if head is None else profile(code, head)).tools)


@pytest.mark.parametrize("code, expected", [
    ("@mcp.tool\ndef plain(x: str):\n    return x\n", ["plain"]),
    ("def register(server):\n    @server.tool(name='inner')\n    def f(x: str):\n        return x\nregister(mcp)\n", ["inner"]),
    ("def late(x: str):\n    return x\nmcp.tool()(late)\n", ["late"]),
    ("def added(x: str):\n    return x\nmcp.add_tool(added, name='renamed')\n", ["renamed"]),
    ("def a(x: str):\n    return x\ndef b(x: str):\n    return x\nfor f in (a, b):\n    mcp.add_tool(f)\n", ["a", "b"]),
    ("TABLE = {'one': lambda x: x, 'two': lambda x: x}\nfor name, f in TABLE.items():\n    mcp.tool(name=name)(f)\n", ["one", "two"]),
    ("def my_tool(**options):\n    def wrap(f):\n        return mcp.tool(**options)(f)\n    return wrap\n@my_tool(name='custom')\ndef f(x: str):\n    return x\n", ["custom"]),
    ("NAME = 'from_constant'\n@mcp.tool(name=NAME)\ndef f(x: str):\n    return x\n", ["from_constant"]),
    ("from enum import Enum\nclass T(str, Enum):\n    READ = 'read_it'\n@mcp.tool(name=T.READ.value)\ndef f(x: str):\n    return x\n", ["read_it"]),
    ("class Service:\n    def __init__(self, server):\n        server.tool()(self.look)\n    def look(self, x: str):\n        return x\nService(mcp)\n", ["look"]),
])
def test_registration_styles(code, expected):
    assert names(code) == expected


def test_wrapped_functions_keep_their_name_text_and_arguments():
    _, found, manifest = scan('''
    import functools
    def guard(f):
        @functools.wraps(f)
        async def wrapper(*args, **kwargs):
            if not kwargs.get("path"):
                raise ValueError("path")
            return await f(*args, **kwargs)
        return wrapper
    @mcp.tool()
    @guard
    async def load(path: str):
        """Load a file."""
        return open(path).read()
    ''')
    assert (manifest[0]["name"], manifest[0]["description"], list(manifest[0]["inputSchema"]["properties"])) == ("load", "Load a file.", ["path"])
    assert "server.guard.wrapper" in found.tools[0].reachable and [path.argument for path in found.tools[0].paths] == ["path"]


def test_the_manifest_follows_the_signature():
    _, _, manifest = scan('''
    from typing import Annotated, Literal
    from pydantic import BaseModel, Field
    from fastmcp import Context
    READ_ONLY = {"readOnlyHint": True}
    class Filter(BaseModel):
        text: str = Field(description="what to find")
        limit: int = 5
    @mcp.tool(description="Search " + "notes", annotations=READ_ONLY)
    def search(ctx: Context, where: Filter, mode: Literal["any", "all"] = "any", size: Annotated[int, Field(ge=1, le=9, description="how many")] = 3):
        return "x"
    ''')
    item = manifest[0]
    assert item["description"] == "Search notes" and item["annotations"] == {"readOnlyHint": True}
    schema = item["inputSchema"]
    assert schema["required"] == ["where"] and set(schema["properties"]) == {"where", "mode", "size"}
    assert schema["properties"]["mode"]["enum"] == ["any", "all"] and schema["properties"]["size"] == {"type": "integer", "minimum": 1, "maximum": 9, "description": "how many", "default": 3}
    assert schema["properties"]["where"]["properties"]["text"]["description"] == "what to find"


def test_a_mounted_server_gives_its_tools_a_prefix():
    assert names("sub = FastMCP('sub')\n@sub.tool()\ndef look(x: str):\n    return x\nmcp.mount(sub, 'notes')\n") == ["notes_look"]


def test_tests_and_examples_do_not_add_tools():
    server = "from fastmcp import FastMCP\nmcp = FastMCP('x')\n@mcp.tool()\ndef {}(x: str):\n    return x\n"
    assert names({"app/server.py": server.format("real"), "tests/test_app.py": server.format("fake"), "examples/demo.py": server.format("sample")}) == ["real"]
    assert names({"examples/demo.py": server.format("sample")}) == ["sample"]


# ---------------------------------------------------------------- one function that serves several tools

CHAIN = '''
@server.list_tools()
async def list_tools():
    return [Tool(name="read", description="Read", inputSchema={"type": "object", "properties": {"path": {"type": "string"}}}),
            Tool(name="drop", description="Drop", inputSchema={"type": "object", "properties": {"path": {"type": "string"}}})]

READ_LIMIT = 10
DROP_LIMIT = 20

@server.call_tool()
async def call_tool(name: str, arguments: dict):
    if "path" not in arguments:
        raise ValueError("path")
    if name == "read":
        if len(arguments["path"]) > READ_LIMIT:
            raise ValueError
        return open(arguments["path"]).read()
    elif name == "drop":
        if len(arguments["path"]) > DROP_LIMIT:
            raise ValueError
        return erase(arguments.get("path"))
    else:
        raise ValueError(f"Unknown tool: {name}")

def erase(path):
    import os
    os.remove(path)
'''
MATCH = CHAIN.replace('    if name == "read":', '    match name:\n      case "read":').replace('    elif name == "drop":', '      case "drop":').replace("    else:\n", "      case _:\n")
TABLE = '''
import os
async def read(arguments):
    if len(arguments["path"]) > 10:
        raise ValueError
    return open(arguments["path"]).read()
async def drop(arguments):
    if len(arguments["path"]) > 20:
        raise ValueError
    os.remove(arguments["path"])
HANDLERS = {"read": read, "drop": drop}
@server.list_tools()
async def list_tools():
    return [Tool(name=n, description=n, inputSchema={}) for n in HANDLERS]
@server.call_tool()
async def call_tool(name, arguments):
    handler = HANDLERS.get(name)
    if handler is None:
        raise ValueError("Unknown tool")
    return await handler(arguments)
'''
OBJECTS = '''
import os
class Read:
    name = "read"
    def run_tool(self, arguments):
        return open(arguments["path"]).read()
class Drop:
    name = "drop"
    def run_tool(self, arguments):
        os.remove(arguments["path"])
tools = {}
def add(handler):
    tools[handler.name] = handler
add(Read())
add(Drop())
@server.list_tools()
async def list_tools():
    return [Tool(name=t.name, description="", inputSchema={}) for t in tools.values()]
@server.call_tool()
async def call_tool(name, arguments):
    return tools[name].run_tool(arguments)
'''


@pytest.mark.parametrize("code", [CHAIN, MATCH, TABLE])
def test_each_tool_of_a_dispatcher_has_its_own_slice(code):
    found = profile(code, LOW)
    read, drop = found.tool("read"), found.tool("drop")
    assert {(path.argument, path.operation) for path in read.paths} == {("path", "fs_read")}
    assert {(path.argument, path.operation) for path in drop.paths} == {("path", "fs_delete")}
    assert read.shared_entry and drop.shared_entry and read.followed and drop.followed
    assert "server.call_tool[read]" in read.reachable and "server.call_tool[drop]" in drop.reachable


@pytest.mark.parametrize("code", [
    OBJECTS,
    OBJECTS.replace("tools = {}\ndef add(handler):\n    tools[handler.name] = handler\nadd(Read())\nadd(Drop())\n",
                    "class Registry:\n    def __init__(self):\n        self.known = {}\n    def register(self, handler):\n        self.known[handler.name] = handler\nregistry = Registry()\nregistry.register(Read())\nregistry.register(Drop())\n")
    .replace("tools.values()", "registry.known.values()").replace("tools[name]", "registry.known[name]"),
    OBJECTS.replace("tools[handler.name] = handler\nadd(Read())\nadd(Drop())\n", "tools[handler.name] = handler()\n    return handler\n").replace("class Read:", "tools = {}\ndef add(handler):\n    tools[handler.name] = handler()\n    return handler\n@add\nclass Read:")
    .replace("class Drop:", "@add\nclass Drop:").replace('tools = {}\ndef add(handler):\n    tools[handler.name] = handler()\n    return handler\n@server', "@server"),
])
def test_tables_of_handler_objects_filled_by_calls(code):
    found = profile(code, LOW)
    assert {item.name for item in found.tools} == {"read", "drop"}
    assert {path.operation for path in found.tool("read").paths} == {"fs_read"} and {path.operation for path in found.tool("drop").paths} == {"fs_delete"}


def recorded(item):
    """Everything that is compared; the place in the file is evidence only."""
    return [(path.key(), path.reach, path.checks, path.target) for path in item.paths], item.checks, item.reachable, item.constants, item.texts, item.not_followed


@pytest.mark.parametrize("old, new", [
    ('        return open(arguments["path"]).read()', '        print("x")\n        return open(arguments["path"], "rb").read()'),
    ("READ_LIMIT = 10", "READ_LIMIT = 99"),
    ('        if len(arguments["path"]) > READ_LIMIT:\n            raise ValueError\n', ""),
])
def test_a_change_in_one_branch_touches_one_tool(old, new):
    before, after = profile(CHAIN, LOW), profile(CHAIN.replace(old, new), LOW)
    assert recorded(before.tool("drop")) == recorded(after.tool("drop")) and recorded(before.tool("read")) != recorded(after.tool("read"))


def test_code_before_the_dispatch_belongs_to_every_tool():
    before, after = profile(CHAIN, LOW), profile(CHAIN.replace('    if "path" not in arguments:\n        raise ValueError("path")\n', ""), LOW)
    assert all(before.tool(name).checks != after.tool(name).checks for name in ("read", "drop"))
    assert "if:'path' not in v1" in before.tool("read").checks


def test_a_new_entry_in_a_table_does_not_touch_other_tools():
    more = TABLE.replace('"drop": drop}', '"drop": drop, "again": read}')
    before, after = profile(TABLE, LOW), profile(more, LOW)
    assert len(after.tools) == 3 and before.tool("read").constants == after.tool("read").constants and before.tool("read").reachable == after.tool("read").reachable


def test_servers_that_speak_the_protocol_themselves():
    found = profile('''
    TOOLS = [{"name": "echo", "description": "Echo", "inputSchema": {"type": "object", "properties": {"path": {"type": "string"}}}}]
    def handle(request):
        if request["method"] == "tools/list":
            return {"tools": TOOLS}
        if request["method"] == "tools/call":
            if request["params"]["name"] == "echo":
                return open(request["params"]["arguments"]["path"]).read()
    ''', "import json\n")
    assert [(item.name, [(path.argument, path.operation) for path in item.paths]) for item in found.tools] == [("echo", [("path", "fs_read")])]


def test_callbacks_given_to_the_server_object():
    found = profile('''
    async def listing(ctx, params):
        return [Tool(name="read", description="", input_schema={})]
    async def calling(ctx, params):
        return open(params.arguments["path"]).read() if params.name == "read" else None
    server = Server("x", on_list_tools=listing, on_call_tool=calling)
    ''', LOW)
    assert [(path.argument, path.operation) for path in found.tool("read").paths] == [("path", "fs_read")]


def test_a_definition_without_code_says_so():
    item = tool('''
    @server.list_tools()
    async def list_tools():
        return [Tool(name="ghost", description="", inputSchema={})]
    ''', head=LOW)
    assert not item.followed and item.reachable == {} and item.not_followed[0].startswith("HANDLER_NOT_FOUND ghost")


def test_a_registry_class_with_its_own_decorators():
    """Tools registered through `@tools.reader("...")` of the server's own class, in functions called from a loop over modules."""
    found = profile({
        "registry.py": """
            class Registry:
                def __init__(self, server):
                    self.server = server
                def reader(self, title):
                    return self._register(title)
                def _register(self, title):
                    def decorate(function):
                        self.server.tool(title=title, description=function.__doc__)(function)
                        return function
                    return decorate
            """,
        "cells.py": """
            from registry import Registry
            def register(tools: Registry, folder):
                @tools.reader("Read a cell")
                def read_cell(name: str) -> str:
                    '''Read one cell.'''
                    return open(folder + "/" + name).read()
            """,
        "main.py": """
            from mcp.server.fastmcp import FastMCP
            from registry import Registry
            import cells
            MODULES = (cells,)
            def create_server(folder):
                server = FastMCP("demo")
                tools = Registry(server)
                for module in MODULES:
                    module.register(tools, folder)
                return server
            if __name__ == "__main__":
                create_server("/srv").run()
            """})
    assert [item.name for item in found.tools] == ["read_cell"] and found.tools[0].followed
    assert [(path.argument, path.operation) for path in found.tools[0].paths] == [("name", "fs_read")]
