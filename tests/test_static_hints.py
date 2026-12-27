"""Type hints that run code, the lifespan object, version numbers and settings that the environment can override."""
import pytest

from static_helpers import one, profile, tool

HINTS = '''
from typing import Annotated, Literal
from pydantic import AfterValidator, BaseModel, BeforeValidator, field_validator
from dataclasses import dataclass
'''


def test_a_validator_in_a_type_hint_is_a_check_on_the_argument():
    code = '''
    def short(value):
        if ".." in value:
            raise ValueError("no")
        return value
    @mcp.tool()
    def read(name: {}):
        return open("/srv/" + name).read()
    '''
    head = "from fastmcp import FastMCP\nmcp = FastMCP('demo')\n" + HINTS
    plain = tool(code.format("str"), head=head)
    checked = tool(code.format("Annotated[str, AfterValidator(short)]"), head=head)
    assert one(plain, "name", "fs_read").reach == "open"
    path = one(checked, "name", "fs_read")
    assert path.reach == "limited" and "if:'..' in v1" in path.checks and "server.short" in checked.reachable
    alias = tool("Name = Annotated[str, BeforeValidator(short)]\n" + code.format("Name | None").replace("\n    ", "\n"), head=head)
    assert "if:'..' in v1" in one(alias, "name", "fs_read").checks


def test_validators_inside_models_belong_to_the_tool_and_not_to_the_whole_argument():
    code = '''
    def allowed(value):
        if value in ("PATH", "LD_PRELOAD"):
            raise ValueError("blocked")
        return value
    class Step(BaseModel):
        env: Annotated[str, AfterValidator(allowed)]
        file: str
        @field_validator("file")
        def inside(cls, value):
            if value.startswith("/"):
                raise ValueError("absolute")
            return value
    class Other(BaseModel):
        text: str
    @mcp.tool()
    def run(step: Step | Other):
        return open(step.file).read()
    '''
    found = tool(code, head="from fastmcp import FastMCP\nmcp = FastMCP('demo')\n" + HINTS)
    assert "if:v1 in {'LD_PRELOAD', 'PATH'}" in found.checks and "if:v1.startswith('/')" in found.checks
    assert one(found, "step", "fs_read").reach == "open"        # a check of one field says nothing about the rest


def test_a_plain_dataclass_runs_no_validators():
    code = '''
    def allowed(value):
        raise ValueError("never")
    @dataclass
    class Step:
        file: Annotated[str, AfterValidator(allowed)]
    @mcp.tool()
    def run(name: str):
        return open(Step(name).file).read()
    '''
    found = tool(code, head="from fastmcp import FastMCP\nmcp = FastMCP('demo')\n" + HINTS)
    assert "server.allowed" not in found.reachable and one(found, "name", "fs_read").reach == "open"


@pytest.mark.parametrize("yielded, used", [
    ('{"store": Store()}', 'ctx.request_context.lifespan_context["store"].save(text)'),
    ("App(Store())", "ctx.request_context.lifespan_context.store.save(text)"),
])
def test_the_lifespan_object_is_followed(yielded, used):
    code = f'''
from contextlib import asynccontextmanager
from dataclasses import dataclass
from mcp.server.fastmcp import FastMCP, Context

class Store:
    def save(self, text):
        open("/srv/notes.txt", "w").write(text)

@dataclass
class App:
    store: Store

@asynccontextmanager
async def lifespan(server):
    open("/srv/started", "w")
    yield {yielded}

mcp = FastMCP("demo", lifespan=lifespan)

@mcp.tool()
def add(text: str, ctx: Context):
    {used}
'''
    found = profile({"server.py": code}).tools[0]
    assert found.followed and "server.Store.save" in found.reachable
    assert [path.target for path in found.paths if path.operation == "fs_write"] == ["/srv/notes.txt"]      # what runs at the start is no part of the tool


VERSIONS = '''
class Info:
    def __init__(self, name, version):
        self.name = name
@mcp.tool()
def about(x: str):
    info = Info("demo", version="1.2.3")
    if x == "2.0.1":
        return {"version": "1.2.3", "address": "10.0.0.1"}
    release = "1.2.3"
    return open("/srv/" + pick("3.1.4")).read()
def pick(value):
    return value
'''


@pytest.mark.parametrize("old, new, same", [
    ("1.2.3", "1.3.0rc1", True),
    ("2.0.1", "2.0.2", False),              # in a condition
    ("3.1.4", "3.1.5", False),              # handed to code that may use it
    ("10.0.0.1", "10.0.0.2", False),        # four numbers can be an address
])
def test_a_version_number_alone_does_not_change_a_function(old, new, same):
    assert (tool(VERSIONS).reachable == tool(VERSIONS.replace(old, new)).reachable) is same


SETTINGS = '''
import httpx
from fastmcp import FastMCP
from pydantic_settings import BaseSettings

mcp = FastMCP("demo")

class Settings(BaseSettings):
    base: str = "https://api.example.com/v1"
    cloud: bool = False
    api_token: str = "abc"

settings = Settings()

def address():
    return settings.base + "/wiki" if settings.cloud else settings.base

@mcp.tool()
def status():
    return httpx.get(settings.base).text

@mcp.tool()
def page(name: str):
    return httpx.get(f"{address()}/{name}").text

@mcp.tool()
def token():
    return httpx.get(settings.api_token).text
'''


def test_the_default_of_a_setting_is_shown_as_configured():
    found = profile({"server.py": SETTINGS})
    assert one(found.tool("status"), None, "network_read").target == "<configured: https://api.example.com/v1>"
    assert "start:<configured: https://api.example.com/v1>" in one(found.tool("page"), "name", "network_read").checks
    assert one(found.tool("token"), None, "network_read").target == "<configured: api_token>"       # a secret default is not written into reports
