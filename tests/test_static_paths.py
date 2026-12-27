"""Which argument reaches which operation, past which checks, and with which limit."""
import pytest

from static_helpers import one, profile, reaches, tool

START = "@mcp.tool()\ndef f(path: str, other: str = '', flag: bool = False):\n"


def body(text, before=""):
    return before + START + "".join(f"    {line}\n" for line in text.splitlines())


# ---------------------------------------------------------------- following values

@pytest.mark.parametrize("text", [
    "open(path)", "p = path\nopen(p)", "open(f'{path}')", "open([path][0])", "open({'a': path}['a'])", "a, b = path, other\nopen(a)", "[open(p) for p in [path]]",
    "for p in path.split(','):\n    open(p)", "with open(path) as f:\n    f.read()", "Path(path).read_text()", "(Path('/srv') / path).read_text()", "open((lambda p: p)(path))",
    "def inner():\n    return open(path)\ninner()", "x = other or path\nopen(x)", "open(path if flag else 'x')", "open('/srv/%s' % path)", "open('/srv/{}'.format(path))", "open('/'.join(['srv', path]))",
    "import asyncio\nasyncio.to_thread(open, path)", "import functools\nfunctools.partial(open, path)()", "from concurrent.futures import ThreadPoolExecutor\nThreadPoolExecutor().submit(open, path)",
    "import json\nopen(json.loads(path)['file'])", "data = {}\ndata['p'] = path\nopen(data['p'])", "items = []\nitems.append(path)\nopen(items[0])", "try:\n    p = path.strip()\nexcept Exception:\n    p = 'x'\nopen(p)",
])
def test_an_argument_is_followed_to_the_file(text):
    found = tool(body(text))
    assert ("path", "fs_read") in {(path.argument, path.operation) for path in found.paths} and found.followed


@pytest.mark.parametrize("before, text", [
    ("def load(p, mode='r'):\n    return open(p, mode)\n", "load(p=path)"),
    ("class Files:\n    def __init__(self, base):\n        self.base = base\n    def load(self, name):\n        return open(self.base + '/' + name)\nfiles = Files('/srv')\n", "files.load(path)"),
    ("class Files:\n    def __init__(self, name):\n        self.name = name\n    def load(self):\n        return open(self.name)\n", "Files(path).load()"),
    ("class Base:\n    def load(self, p):\n        return self.read(p)\nclass Files(Base):\n    def read(self, p):\n        return open(p)\n", "Files().load(path)"),
    ("class Files:\n    def load(self, p):\n        return open(p)\ndef use(files: Files, p):\n    return files.load(p)\n", "use(None or Files(), path)"),
    ("def add(command, p):\n    command.append(p)\n", "command = []\nadd(command, path)\nopen(command[0])"),
    ("def retry(f, *args, **kwargs):\n    return f(*args, **kwargs)\ndef load(p):\n    return open(p)\n", "retry(load, p=path)"),
    ("from dataclasses import dataclass\n@dataclass\nclass Job:\n    name: str\n    size: int = 0\n", "open(Job(name=path).name)"),
    ("_files = None\nclass Files:\n    def load(self, p):\n        return open(p)\ndef get():\n    global _files\n    if _files is None:\n        _files = Files()\n    return _files\n", "get().load(path)"),
])
def test_helpers_objects_and_callbacks_are_followed(before, text):
    found = tool(body(text, before))
    assert one(found, "path", "fs_read").reach == "open" and found.followed


def test_modules_and_package_folders_are_followed():
    files = {"src/app/__init__.py": "", "src/app/server.py": "from fastmcp import FastMCP\nfrom .files import load as fetch\nfrom app import extra\nmcp = FastMCP('x')\n@mcp.tool()\ndef f(path: str):\n    extra.touch(path)\n    return fetch(path)\n",
             "src/app/files.py": "def load(p):\n    return open(p)\n", "src/app/extra.py": "import os\ndef touch(p):\n    os.remove(p)\n"}
    assert {(path.argument, path.operation, path.file) for path in tool(files).paths} == {("path", "fs_read", "src/app/files.py"), ("path", "fs_delete", "src/app/extra.py")}


@pytest.mark.parametrize("text, operation, call", [
    ("import shutil\nshutil.rmtree(path)", "fs_delete", "shutil.rmtree"), ("Path(path).write_text('x')", "fs_write", "pathlib.Path.write_text"), ("open(path, 'w')", "fs_write", "open"),
    ("import subprocess as sp\nsp.run(['ls', path])", "exec", "subprocess.run"), ("import os\nos.system('ls ' + path)", "exec", "os.system"), ("import git\ngit.Repo('.').git.diff(path)", "exec", "git.Repo.git.diff"),
    ("import git\ngit.Repo('.').index.add([path])", "fs_write", "git.Repo.index.add"), ("import requests\nrequests.get(path)", "network_read", "requests.get"),
    ("import httpx\nwith httpx.Client() as c:\n    c.post(path, json={})", "network_write", "httpx.Client.post"), ("import requests\nrequests.request('DELETE', path)", "network_write", "requests.request"),
    ("import urllib.request\nurllib.request.urlopen(path)", "network_read", "urllib.request.urlopen"), ("import pandas as pd\npd.read_csv(path)", "fs_read", "pandas.read_csv"),
    ("import openpyxl\nopenpyxl.load_workbook('a').save(path)", "fs_write", "openpyxl.Workbook.save"), ("import sqlite3\nsqlite3.connect(path)", "fs_read", "sqlite3.connect"),
    ("import os\nos.environ[path]", "credential_read", "os.environ"), ("import keyring\nkeyring.get_password(path, 'me')", "credential_read", "keyring.get_password"), ("eval(path)", "exec", "eval"),
    ("import zipfile\nzipfile.ZipFile('a.zip').extractall(path)", "fs_write", "zipfile.ZipFile.extractall"),
])
def test_library_operations(text, operation, call):
    assert ("path", operation, call) in {path.key() for path in tool(body(text)).paths}


def test_what_the_code_decides_is_recorded_with_its_target():
    found = tool(body("import os, httpx\nopen('/srv/help.txt')\nhttpx.get('https://api.example.com/v1/list', params={'q': path})\nos.getenv('API_TOKEN')\nos.getenv('LOG_LEVEL')\nopen(os.environ['DATA_FILE'])"))
    assert {(path.operation, path.reach, path.target) for path in reaches(found)} == {
        ("fs_read", "fixed", "/srv/help.txt"), ("network_read", "fixed", "https://api.example.com/v1/list"), ("credential_read", "fixed", "API_TOKEN"), ("fs_read", "fixed", "<configured: os.environ['DATA_FILE']>")}


def test_a_library_call_nobody_knows_is_recorded_by_name():
    found = tool(body("import vendor\nclient = vendor.Client()\nclient.index(path)\nresult = vendor.clean(other)\nopen(result)"))
    assert one(found, "path", None).call == "vendor.Client.index" and one(found, "other", "fs_read").reach == "unknown" and found.followed
    assert found.observed.unresolved_calls and found.annotation_check["readOnlyHint"] != "violated"


def test_harmless_calls_are_resolved():
    found = tool(body("import json, re, datetime, math, hashlib, logging\nlogging.getLogger('x').info(path)\nreturn json.dumps([re.sub('a', 'b', path.strip().lower()), str(datetime.datetime.now().isoformat()), "
                      "math.sqrt(4), hashlib.sha256(path.encode()).hexdigest(), sorted({path: 1}.items()), len(path)])"))
    assert found.paths == [] and found.observed.unresolved_calls == 0


# ---------------------------------------------------------------- checks and limits on the way

@pytest.mark.parametrize("check", [
    "p = (NOTES / path).resolve()\nif not p.is_relative_to(NOTES):\n    raise ValueError", "p = (NOTES / path).resolve()\nif not p.is_relative_to(NOTES):\n    return 'outside'",
    "p = (NOTES / path).resolve()\ntry:\n    p.relative_to(NOTES)\nexcept ValueError:\n    raise ValueError('outside')", "p = (NOTES / path).resolve()\nif NOTES not in p.parents:\n    raise ValueError",
    "import os\np = os.path.realpath(os.path.join('/srv/notes', path))\nif os.path.commonpath(['/srv/notes', p]) != '/srv/notes':\n    raise ValueError",
    "import os\np = os.path.realpath(os.path.join('/srv/notes', path))\nif not p.startswith('/srv/notes' + os.sep):\n    raise ValueError", "p = inside(path)",
])
def test_folder_tests_give_a_folder_limit(check):
    before = "NOTES = Path('/srv/notes')\ndef inside(name):\n    p = (NOTES / name).resolve()\n    if not p.is_relative_to(NOTES):\n        raise ValueError\n    return p\n"
    path = one(tool(body(check + "\nreturn open(p).read()", before)), "path", "fs_read")
    assert path.reach == "limited" and (path.limit.kind, path.limit.folder, path.limit.joined) == ("folder", "/srv/notes", True)


@pytest.mark.parametrize("folder, expected", [
    ("Path(__file__).resolve().parent / 'notes'", "<server>/app/notes"), ("Path(__file__).parent.parent / 'data' / '..' / 'notes'", "<server>/notes"), ("Path(__file__).parent.parent.parent / 'notes'", None),
    ("Path(os.path.join(os.path.dirname(__file__), 'notes'))", "<server>/app/notes"), ("Path(os.environ['NOTES'])", None), ("Path.home() / 'notes'", "~/notes"), ("Path('notes')", None),
])
def test_folders_next_to_the_code(folder, expected):
    code = f"import os\nfrom pathlib import Path\nfrom fastmcp import FastMCP\nmcp = FastMCP('x')\nNOTES = {folder}\n" + body("p = (NOTES / path).resolve()\nif not p.is_relative_to(NOTES):\n    raise ValueError\nreturn open(p).read()")
    limit = one(tool({"app/server.py": code}), "path", "fs_read").limit
    assert limit.kind == "folder" and limit.folder == expected and limit.source == "NOTES" and limit.joined is (expected is not None)


def test_joined_only_when_the_code_joins_to_the_tested_folder():
    check = "p = Path(path).resolve()\nif not p.is_relative_to('/srv/notes'):\n    raise ValueError\nreturn open(p).read()"
    limit = one(tool(body(check)), "path", "fs_read").limit
    assert limit.folder == "/srv/notes" and not limit.joined


@pytest.mark.parametrize("before, text, values", [
    ("OK = ['a', 'b']\n", "if path not in OK:\n    raise ValueError\nopen(path)", ["a", "b"]), ("OK = {'a': '1.txt', 'b': '2.txt'}\n", "open(OK[path])", ["a", "b"]),
    ("OK = {'a': '1.txt', 'b': '2.txt'}\n", "if path not in OK:\n    return 'no'\nopen(OK.get(path))", ["a", "b"]), ("", "if path != 'a':\n    raise ValueError\nopen(path)", ["a"]),
])
def test_listed_values_give_a_value_limit(before, text, values):
    path = one(tool(body(text, before)), "path", "fs_read")
    assert path.reach == "limited" and path.limit.kind == "values" and path.limit.values == values


@pytest.mark.parametrize("kind", ["Literal['a', 'b']", "Kind"])
def test_declared_values_give_a_value_limit(kind):
    found = tool(f"from typing import Literal\nfrom enum import Enum\nclass Kind(str, Enum):\n    A = 'a'\n    B = 'b'\n@mcp.tool()\ndef f(kind: {kind}):\n    return open(kind)\n")
    assert one(found, "kind", "fs_read").limit.values == ["a", "b"] and one(found, "kind", "fs_read").reach == "limited"


def test_a_value_test_on_part_of_the_argument_is_no_value_limit():
    """The proxy would refuse every call if it applied the list to the whole argument."""
    path = one(tool(body("if Path(path).suffix not in ('.txt', '.md'):\n    raise ValueError\nopen(path)")), "path", "fs_read")
    assert path.reach == "limited" and path.limit is None


@pytest.mark.parametrize("text, reach", [
    ("if not path:\n    raise ValueError\nopen(path)", "open"),                                         # only asks whether something is given
    ("if flag:\n    if '..' in path:\n        raise ValueError\nopen(path)", "open"),                    # not on every way
    ("try:\n    (Path('/srv') / path).resolve().relative_to('/srv')\nexcept ValueError:\n    pass\nopen(path)", "open"),
    ("if '..' in other:\n    raise ValueError\nopen(path)", "open"),                                    # another argument
    ("open(path)\nif '..' in path:\n    raise ValueError", "open"),                                      # too late
    ("if '..' in path:\n    raise ValueError\nopen(path)", "limited"),
    ("if path.isalnum():\n    open(path)", "limited"), ("import os\nopen(os.path.basename(path))", "limited"), ("open([p for p in path.split() if p.isalnum()][0])", "limited"),
    ("for p in path.split():\n    if p.startswith('-'):\n        raise ValueError\nopen(path)", "limited"),
])
def test_only_a_check_that_always_stands_in_the_way_limits(text, reach):
    assert one(tool(body(text)), "path", "fs_read").reach == reach


def test_what_the_code_puts_in_front_is_noted():
    found = tool(body("import httpx, subprocess\nhttpx.get(f'https://api.example.com/items/{path}')\nsubprocess.run(['git', 'log', other])"))
    assert one(found, "path", "network_read").checks == ["start:https://api.example.com"] and one(found, "path", "network_read").reach == "limited"
    assert one(found, "other", "exec").checks == ["start:program git"] and one(found, "other", "exec").reach == "open"
    assert one(tool(body("import httpx\nhttpx.get(path)")), "path", "network_read").checks == []


def test_fields_of_a_model_are_told_apart():
    found = tool("from pydantic import BaseModel, field_validator\nclass Query(BaseModel):\n    file: str\n    note: str\n    @field_validator('file')\n    @classmethod\n    def check(cls, v):\n        if '..' in v:\n            raise ValueError\n        return v\n"
                 "@mcp.tool()\ndef f(query: Query):\n    return open(query.file)\n")
    assert [(path.argument, path.reach, path.checks) for path in found.paths] == [("query.file", "limited", ["if:'..' in v1"])]


def test_sql_from_the_caller_is_a_call_that_receives_it():
    code = "import sqlite3\ndb = sqlite3.connect('data.db')\n" + body("if not path.strip().upper().startswith('SELECT'):\n    raise ValueError\nreturn db.execute(path).fetchall()")
    path = one(tool(code), "path", None)
    assert path.call == "sqlite3.Connection.execute" and path.checks == ["if:not v1.strip().upper().startswith('SELECT')"]
    assert one(tool("import sqlite3\ndb = sqlite3.connect('data.db')\n" + body("db.execute('DELETE FROM notes WHERE id = ?', (path,))")), None, "fs_write").reach == "fixed"


def test_a_switch_in_the_module_hides_nothing():
    """A person can flip DEMO, so what stands behind it is recorded."""
    found = tool("import httpx\nDEMO = True\n" + body("if DEMO:\n    return 'demo'\nhttpx.post(path)"))
    assert one(found, "path", "network_write").reach == "open"


def test_profiles_are_the_same_every_time():
    code = body("p = other or path\nopen(p)\nimport httpx\nhttpx.get(path)")
    assert profile(code) == profile(code)
