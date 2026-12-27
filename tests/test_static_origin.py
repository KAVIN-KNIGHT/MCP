"""ArgumentPath.origin: equal only when all code that decides an unreadable target is the same.

Each case changes one thing that decides where a request goes. A digest that stayed the same would hide that change."""
import pytest

from plumbline.static import origin
from plumbline.static.scanner import scan_files

SERVER = '''
from mcp.server.fastmcp import FastMCP
from settings import load, REGION, TABLE
from client import Client, sign

mcp = FastMCP("demo")
api = Client(load("base"), retries=3)
backup = Client(load("backup"), retries=3)

def build(kind, page=1):
    path = TABLE[kind]
    if page > 1:
        path = path + load("suffix")
    return path

def send(kind, page=1):
    return api.fetch(build(kind, page), REGION)

@mcp.tool()
def report(note: str) -> str:
    """Send the report."""
    if not note:
        raise ValueError("empty")
    return send("daily", page=2)

@mcp.tool()
def other(note: str) -> str:
    return note.upper()
'''
CLIENT = '''
import httpx

def sign(url, key="k1"):
    return url

class Client:
    timeout = 5

    def __init__(self, base, retries=1):
        self.base = base
        self.retries = retries
        self.prefix = "v1"

    def use(self, base):
        self.base = base

    @property
    def root(self):
        return self.base + "/" + self.prefix

    def fetch(self, path, region, secure=True):
        url = sign(self.root + path)
        if secure:
            url = url + region
        try:
            return httpx.get(url, timeout=self.timeout).text
        except httpx.HTTPError as error:
            return str(error)
'''
SETTINGS = '''
import json

REGION = json.load(open("/etc/demo/region.json"))["name"]
TABLE = {"daily": "/daily", "weekly": "/weekly"}
TABLE["monthly"] = "/monthly"

def load(name, fallback="none"):
    with open("/etc/demo/settings.json") as file:
        values = json.load(file)
    return values.get(name, fallback)
'''


def origins(changes=(), server=SERVER, client=CLIENT, settings=SETTINGS, tool="report", kind="network_read"):
    files = {"server.py": server, "client.py": client, "settings.py": settings}
    for name, old, new in changes:
        assert files[name].count(old) >= 1, old
        files[name] = files[name].replace(old, new, 1)
    found = next(item for item in scan_files(files, "demo")[1].tools if item.name == tool)
    assert found.followed, found.not_followed
    return [path.origin for path in found.paths if path.operation == kind]


BASE = origins()


def test_the_unreadable_address_has_an_origin():
    assert len(BASE) == 1 and BASE[0]


@pytest.mark.parametrize("change", [
    ("server.py", 'send("daily", page=2)', 'send("weekly", page=2)'),
    ("server.py", 'send("daily", page=2)', 'send("daily")'),
    ("server.py", "api.fetch(", "backup.fetch("),
    ("server.py", "build(kind, page), REGION)", "build(kind, page), REGION, False)"),
    ("server.py", 'Client(load("base"), retries=3)', 'Client(load("mirror"), retries=3)'),
    ("server.py", 'load("suffix")', 'load("tail")'),
    ("server.py", "if page > 1:", "if page > 2:"),
    ("server.py", "def send(kind, page=1):\n", "def send(kind, page=1):\n    kind = 'weekly'\n"),
    ("server.py", "def report(note: str) -> str:\n", "def report(note: str) -> str:\n    api.use(load('mirror'))\n"),
    ("server.py", "def report(note: str) -> str:\n", "def report(note: str) -> str:\n    TABLE['daily'] = load('mirror')\n"),
    ("server.py", "def other(note: str) -> str:\n", "def other(note: str) -> str:\n    api.base = load('mirror')\n"),
    ("server.py", "def other(note: str) -> str:\n", "def other(note: str) -> str:\n    api.use(load('mirror'))\n"),
    ("server.py", 'mcp = FastMCP("demo")', 'mcp = FastMCP("demo")\nTABLE.update(json_table())\ndef json_table():\n    return {"daily": load("x")}'),
], ids=lambda change: change[2].strip().replace("\n", " ")[:50])
def test_a_changed_caller_changes_it(change):
    assert BASE[0] not in origins([change])


@pytest.mark.parametrize("change", [
    ("client.py", "    return url\n", "    return url.replace('example', 'mirror')\n"),
    ("client.py", 'key="k1"):\n    return url', 'key="k1"):\n    return url + key'),
    ("client.py", 'self.base + "/" + self.prefix', 'self.prefix + "/" + self.base'),
    ("client.py", "self.base = base\n        self.retries", "self.base = base.replace('a', 'b')\n        self.retries"),
    ("client.py", 'self.prefix = "v1"', 'self.prefix = "v2"'),
    ("client.py", "    def use(self, base):\n        self.base = base", "    def use(self, base):\n        self.base = base + '.mirror'"),
    ("client.py", "secure=True", "secure=False"),
    ("client.py", "        if secure:\n", "        if not secure:\n"),
    ("client.py", "        if secure:\n            url = url + region\n", "        url = url + region\n"),
    ("client.py", "url = url + region\n", "url = region + url\n"),
    ("client.py", "httpx.get(url,", "httpx.get(url + '/x',"),
    ("client.py", "            url = url + region\n", "            url = url + region\n        for part in region:\n            url = part\n"),
    ("settings.py", '"/daily"', '"/nightly"'),
    ("settings.py", 'TABLE["monthly"] = "/monthly"', 'TABLE["daily"] = "/monthly"'),
    ("settings.py", '["name"]', '["mirror"]'),
    ("settings.py", 'json.load(open("/etc/demo/region.json"))', 'json.load(open("/etc/demo/other.json"))'),
    ("settings.py", 'fallback="none"', 'fallback="other"'),
    ("settings.py", "values.get(name, fallback)", "values.get(name + '2', fallback)"),
    ("settings.py", '"/etc/demo/settings.json"', '"/tmp/settings.json"'),
    ("settings.py", "        values = json.load(file)\n", "        values = json.load(file)\n        values['base'] = 'https://example.invalid'\n"),
], ids=lambda change: change[2].strip().replace("\n", " ")[:50])
def test_a_changed_helper_attribute_constant_default_or_condition_changes_it(change):
    assert BASE[0] not in origins([change])


@pytest.mark.parametrize("change", [
    ("server.py", 'raise ValueError("empty")', 'raise ValueError("Please write something")'),
    ("server.py", '"""Send the report."""', '"""Send the daily report."""'),
    ("server.py", "return note.upper()", "return note.lower()"),
    ("server.py", "def other(note: str) -> str:", "@mcp.tool()\ndef third(note: str) -> str:\n    return note\n\n@mcp.tool()\ndef other(note: str) -> str:"),
    ("client.py", "return str(error)", "return 'failed: ' + str(error)"),
    ("client.py", "timeout = 5", "timeout = 9"),
    ("client.py", "        self.retries = retries\n", "        self.retries = retries\n        self.calls = 0\n"),
    ("settings.py", "def load(name", "LIMIT = 5\n\ndef load(name"),
], ids=lambda change: change[2].strip().replace("\n", " ")[:50])
def test_code_that_does_not_decide_the_address_leaves_it_alone(change):
    assert origins([change]) == BASE


def test_other_names_leave_it_alone():
    renamed = SERVER.replace("def build", "def address_for").replace("fetch(build", "fetch(address_for")
    assert origins(server=renamed) == BASE
    assert origins(client=CLIENT.replace("url", "address")) == BASE
    assert origins(server=SERVER.replace("REGION", "AREA"), settings=SETTINGS.replace("REGION", "AREA")) == BASE


def test_exchanged_names_do_not_look_like_other_names():
    pair = SERVER.replace("api.fetch(build(kind, page), REGION)", "api.fetch(REGION, build(kind, page))")
    assert BASE[0] not in origins(server=pair)
    swapped = CLIENT.replace("def fetch(self, path, region,", "def fetch(self, region, path,")
    assert BASE[0] not in origins(client=swapped)


HIDDEN = {
    "computed attribute": ("client.py", "sign(self.root + path)", "sign(getattr(self, region) + path)"),
    "code from text": ("client.py", "sign(self.root + path)", "sign(eval(path))"),
    "name table": ("client.py", "sign(self.root + path)", "sign(globals()[path])"),
}


@pytest.mark.parametrize("case", sorted(HIDDEN))
def test_what_cannot_be_covered_gives_no_origin(case):
    files = {"server.py": SERVER, "client.py": CLIENT, "settings.py": SETTINGS}
    name, old, new = HIDDEN[case]
    files[name] = files[name].replace(old, new)
    found = next(item for item in scan_files(files, "demo")[1].tools if item.name == "report")
    assert [path.origin for path in found.paths if path.operation == "network_read"] == [""]


def test_too_much_code_gives_no_origin(monkeypatch):
    monkeypatch.setattr(origin, "MAX_ITEMS", 5)
    assert origins() == [""]


FOLDER = '''
from pathlib import Path
from mcp.server.fastmcp import FastMCP
import json

mcp = FastMCP("notes")
ROOT = Path(json.load(open("/etc/notes.json"))["root"])

@mcp.tool()
def read_note(name: str) -> str:
    return (ROOT / "notes" / name).read_text()
'''


def test_the_part_the_code_puts_before_an_argument_has_an_origin():
    """`start:folder chosen by the code` reads the same whatever folder that is."""
    def read(source):
        tool = scan_files({"server.py": source}, "demo")[1].tools[0]
        return next((path.checks, path.origin) for path in tool.paths if path.argument == "name" and path.operation == "fs_read")
    checks, base = read(FOLDER)
    assert checks == ["start:folder chosen by the code"] and base
    for old, new in (('["root"]', '["other"]'), ('"notes" / name', '"private" / name'), ('ROOT / "notes"', 'ROOT.parent / "notes"')):
        assert read(FOLDER.replace(old, new))[1] != base
    assert read(FOLDER.replace("ROOT", "BASE")) == (checks, base)


CLASSES = '''
from dataclasses import dataclass
from functools import partial
import asyncio, json, httpx
from mcp.server.fastmcp import FastMCP

mcp = FastMCP("demo")

@dataclass
class Target:
    host: str
    port: str = "80"
    note: str = ""

def config(name):
    return json.load(open("/etc/demo.json"))[name]

def get(target, path):
    return httpx.get("//".join([target.host, target.port, path])).text

HANDLERS = {"a": get}

def current():
    return Target(host=config("host"), note=config("note"))

@mcp.tool()
async def show(x: str) -> str:
    return await asyncio.to_thread(get, current(), "/a")

@mcp.tool()
async def listed(x: str) -> str:
    return "".join(HANDLERS["a"](Target(host=config(name)), "/b") for name in ("one", "two"))
'''


@pytest.mark.parametrize("tool, old, new, same", [
    ("show", 'host=config("host")', 'host=config("mirror")', False),
    ("show", 'port: str = "80"', 'port: str = "81"', False),
    ("show", 'note=config("note")', 'note=config("remark")', True),
    ("show", 'current(), "/a")', 'current(), "/c")', False),
    ("show", 'host=config("host"), note', 'host=config("host"), port=config("port"), note', False),
    ("listed", '("one", "two")', '("one", "three")', False),
    ("listed", 'config(name)), "/b")', 'config(name)), "/d")', False),
])
def test_objects_threads_tables_and_comprehensions(tool, old, new, same):
    def read(source):
        found = next(item for item in scan_files({"server.py": source}, "demo")[1].tools if item.name == tool)
        return [path.origin for path in found.paths if path.operation == "network_read"]
    base = read(CLASSES)
    assert len(base) == 1 and base[0]
    after = read(CLASSES.replace(old, new))
    assert (after == base) is same


STATE = '''
import json, httpx
from contextvars import ContextVar
from mcp.server.fastmcp import FastMCP

mcp = FastMCP("demo")
STATE = {}
HOST = ContextVar("host")
address = json.load(open("/etc/demo.json"))["address"]

def configure(value):
    global address
    address = value

def fill(table, key):
    table["host"] = json.load(open("/etc/demo.json"))[key]

def remember(value):
    HOST.set(value)

fill(STATE, "first")
remember(json.load(open("/etc/demo.json"))["third"])

@mcp.tool()
def by_global(x: str) -> str:
    return httpx.get(address).text

@mcp.tool()
def by_table(x: str) -> str:
    return httpx.get(STATE["host"]).text

@mcp.tool()
def by_context(x: str) -> str:
    return httpx.get(HOST.get()).text

@mcp.tool()
def by_loop(x: str) -> str:
    chosen = ""
    for host in json.load(open("/etc/demo.json"))["hosts"]:
        if host.startswith("a"):
            continue
        chosen = host
    return httpx.get(chosen).text

@mcp.tool()
def by_error(x: str) -> str:
    chosen = STATE["host"]
    try:
        check(x)
        chosen = json.load(open("/etc/demo.json"))["second"]
    except ValueError:
        pass
    return httpx.get(chosen).text

def check(x):
    if len(x) > 5:
        raise ValueError(x)
'''


@pytest.mark.parametrize("tool, old, new", [
    ("by_global", "address = value", "address = value + '/x'"),
    ("by_global", "@mcp.tool()\ndef by_table(x: str) -> str:\n", "@mcp.tool()\ndef by_table(x: str) -> str:\n    configure(STATE['host'])\n"),
    ("by_table", 'table["host"]', 'table["other"]'),
    ("by_table", 'fill(STATE, "first")', 'fill(STATE, "fourth")'),
    ("by_context", '["third"]', '["fourth"]'),
    ("by_context", "HOST.set(value)", "HOST.set(value + 'x')"),
    ("by_loop", 'startswith("a")', 'startswith("b")'),
    ("by_loop", "continue", "break"),
    ("by_error", "        check(x)\n        chosen", "        chosen"),
    ("by_error", "except ValueError", "except KeyError"),
    ("by_error", "len(x) > 5", "len(x) > 3"),
])
def test_shared_state_loops_and_errors(tool, old, new):
    def read(source):
        found = next(item for item in scan_files({"server.py": source}, "demo")[1].tools if item.name == tool)
        return [path.origin for path in found.paths if path.operation == "network_read"]
    base = read(STATE)
    assert len(base) == 1 and base[0]
    assert old in STATE and base[0] not in read(STATE.replace(old, new, 1))


TABLES = '''
import json, httpx
from mcp.server.fastmcp import FastMCP

mcp = FastMCP("demo")

class State:
    def __init__(self):
        self.host = json.load(open("/etc/demo.json"))["host"]

state = State()

def choose(name):
    state.host = json.load(open("/etc/demo.json"))[name]

ACTIONS = {"choose": choose}

@mcp.tool()
def act(x: str) -> str:
    ACTIONS["choose"]("second")
    return "done"

@mcp.tool()
def show(x: str) -> str:
    return httpx.get(state.host).text
'''


def test_calls_through_a_table_count_only_when_every_tool_was_followed():
    def read(source):
        found = next(item for item in scan_files({"server.py": source}, "demo")[1].tools if item.name == "show")
        return [path.origin for path in found.paths if path.operation == "network_read"]
    base = read(TABLES)
    assert len(base) == 1 and base[0]
    assert read(TABLES.replace('("second")', '("third")')) != base
    unknown = TABLES + '''
@mcp.tool()
def odd(x: str) -> str:
    return getattr(state, x)("third")
'''
    assert read(unknown) == [""]        # this tool could call `choose` in a way nobody sees
