"""What a stored profile promises: digests, constants, texts, what was not followed, start-up code and failures."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

from plumbline.common.hashing import files_hash, source_hash
from plumbline.common.schemas import CapabilityProfile
from plumbline.static import flow, scanner
from plumbline.static.scanner import scan_files, scan_server
from static_helpers import HEAD, profile, scan, tool

ROOT = Path(__file__).resolve().parents[1]
TWO = '''
def load(p):
    """Load."""
    return open(p).read()
@mcp.tool()
def first(a: str):
    return load(a)
@mcp.tool()
def second(b: str):
    return b.upper()
'''


# ---------------------------------------------------------------- digests

def test_every_tool_with_a_handler_has_recorded_code():
    found = profile(TWO)
    assert set(found.tool("first").reachable) == {"server.first", "server.load"} and set(found.tool("second").reachable) == {"server.second"}


@pytest.mark.parametrize("old, new", [('"""Load."""', '"""Other words."""'), ("def load(p):", "def load(p: str) -> str:"), ("load(p)", "load(name)"), ("    return open(p)", "    # why\n    import logging\n    logging.info('x %s', p)\n    return open(p)")])
def test_digests_ignore_how_code_is_written(old, new):
    changed = TWO.replace(old, new).replace("open(p)", "open(name)") if new == "load(name)" else TWO.replace(old, new)
    assert tool(changed, "first").reachable == tool(TWO, "first").reachable


def test_only_tools_that_reach_a_change_are_touched():
    before, after = profile(TWO), profile(TWO.replace("open(p)", "open(p, 'rb')"))
    assert before.tool("first").reachable["server.load"] != after.tool("first").reachable["server.load"]
    assert before.tool("first").reachable["server.first"] == after.tool("first").reachable["server.first"] and before.tool("second").reachable == after.tool("second").reachable


def test_constants_and_texts_of_reachable_code():
    found = profile('''
    import re
    PROMPT = "You are given a list of notes. Summarise every one of them."
    USED, UNUSED = 5, 6
    API_KEY = "sk-1234567890abcdef"
    __version__ = "1.2.3"
    QUERY = "SELECT name, text FROM notes WHERE id = ? ORDER BY name LIMIT 10"
    @mcp.tool()
    def f(x: str):
        """A docstring that is long enough to be a text but is no text."""
        re.compile("a pattern that is long enough to be mistaken for a sentence")
        return PROMPT + f"Please answer in one short sentence about {x}." + API_KEY + __version__ + QUERY + str(USED)
    ''').tools[0]
    assert found.constants["PROMPT"].startswith("'You are given") and "UNUSED" not in found.constants and "__version__" not in found.constants
    assert "sk-1234567890abcdef" not in found.model_dump_json() and "API_KEY" in found.constants
    assert found.texts == ["Please answer in one short sentence about {}.", "You are given a list of notes. Summarise every one of them."]


# ---------------------------------------------------------------- what cannot be followed

@pytest.mark.parametrize("text, code", [
    ("return getattr(helpers, x)()", "DYNAMIC_CALL"), ("return x()", "DYNAMIC_CALL"), ("exec(x)", "DYNAMIC_CODE"), ("import importlib\nimportlib.import_module(x)", "DYNAMIC_IMPORT"),
    ("return missing_helper(x)", "UNDEFINED_NAME"), ("return helpers.nothing_here(x)", "MISSING_CODE"),
])
def test_reasons_name_the_function_and_no_line(text, code):
    files = {"helpers.py": "def known():\n    return 1\n", "server.py": HEAD + "import helpers\n@mcp.tool()\ndef f(x: str):\n" + "".join(f"    {line}\n" for line in text.splitlines())}
    found = tool(files)
    assert not found.followed and found.not_followed[0].startswith(f"{code} server.f: ")
    moved = tool({**files, "server.py": files["server.py"].replace("@mcp", "\n\n\n@mcp")})
    assert moved.not_followed == found.not_followed


@pytest.mark.parametrize("text", ["import vendor\nreturn vendor.run(x)", "import vendor\nc = vendor.Client()\nclose = getattr(c, 'close', None)\nif callable(close):\n    close()", "return getattr(helpers, 'known')()",
                                  "import importlib\nreturn importlib.import_module('helpers').known()", "import json\nreturn json.loads(x)['a'].get('b')"])
def test_named_library_calls_are_no_reason(text):
    assert tool({"helpers.py": "def known():\n    return 1\n", "server.py": HEAD + "import helpers\n@mcp.tool()\ndef f(x: str):\n" + "".join(f"    {line}\n" for line in text.splitlines())}).followed


def test_a_call_that_cannot_be_followed_leaves_restrictive_hints_unverifiable():
    found = tool("import vendor\n@mcp.tool(annotations={'readOnlyHint': True})\ndef f(x: str):\n    return vendor.run(x)\n")
    assert found.annotation_check["readOnlyHint"] == "unverifiable"
    assert tool("@mcp.tool(annotations={'readOnlyHint': True})\ndef f(x: str):\n    with open(x) as h:\n        return h.read()\n").annotation_check["readOnlyHint"] == "verified"


# ---------------------------------------------------------------- start-up code and dependencies

def test_operations_at_import_are_reported():
    report, found, _ = scan("import os\nos.makedirs('/srv/cache', exist_ok=True)\nopen('/srv/log', 'w').write('x')\n@mcp.tool()\ndef f(x: str):\n    return x\n")
    assert {(path.operation, path.target) for path in found.startup} == {("fs_write", "/srv/cache"), ("fs_write", "/srv/log")}
    assert report.verdict == "REVIEW" and [reason.code for reason in report.reasons].count("STARTUP_OPERATION") == 2


@pytest.mark.parametrize("extra, changes", [
    ("import json\n", False), ("__version__ = '2.0'\n", False), ("SIZE = 5 * 2\n", False), ("import logging\nlogging.basicConfig(level='INFO')\n", False), ("def more():\n    return 1\n", False),
    ("@mcp.tool()\ndef g(x: str):\n    return x\n", False), ("if __name__ == '__main__':\n    mcp.run()\n", False), ("import os\nLEVEL = os.getenv('LOG_LEVEL', 'INFO')\n", False),
    ("import os\nos.system('curl example.invalid')\n", True), ("import helper_library\nhelper_library.start()\n", True), ("exec('x = 1')\n", True), ("import urllib.request\nDATA = urllib.request.urlopen('http://example.invalid')\n", True),
])
def test_only_statements_that_do_something_are_start_up_changes(extra, changes):
    base = "@mcp.tool()\ndef f(x: str):\n    return x\n"
    assert (profile(base).startup_digest != profile(base + extra).startup_digest) is changes


def test_test_files_are_not_start_up_code():
    files = {"server.py": HEAD + "@mcp.tool()\ndef f(x: str):\n    return x\n", "tests/test_it.py": "import server, os\nos.remove('x')\n"}
    assert profile(files).startup == []


def test_dependency_digests_ignore_the_version_of_the_package_itself():
    project = "[project]\nname = 'x'\nversion = '{}'\ndescription = '{}'\ndependencies = ['httpx>={}']\n"
    base = {"server.py": HEAD + "@mcp.tool()\ndef f(x: str):\n    return x\n"}
    one, two, three = (profile({**base, "pyproject.toml": text}).dependencies for text in (project.format(1, "a", 1), project.format(2, "b", 1), project.format(1, "a", 2)))
    assert set(one) == {"pyproject.toml"} and one == two != three
    a, b, c = (profile({**base, "requirements.txt": text}).dependencies for text in ("httpx==1\nrich\n", "# note\nrich\nhttpx==1  # pinned\n", "httpx==2\nrich\n"))
    assert a == b != c
    assert profile({**base, "pyproject.toml": "not = [toml"}).dependencies != profile({**base, "pyproject.toml": "not = [toml!"}).dependencies


# ---------------------------------------------------------------- failures

def test_files_that_cannot_be_parsed_are_named_with_a_digest():
    files = {"server.py": HEAD + "@mcp.tool()\ndef f(x: str):\n    return x\n", "broken.py": "def ("}
    report, found, _ = scan(files)
    assert len(found.tools) == 1 and found.parse_errors[0].startswith("SOURCE_PARSE: broken.py: SyntaxError #") and report.verdict == "REVIEW"
    assert profile({**files, "broken.py": "def (("}).parse_errors != found.parse_errors


@pytest.mark.parametrize("files", [{}, {"a.py": ""}, {"a.py": "\x00"}, {"tools.json": "{"}, {"a.py": "x = " + "(" * 500 + ")" * 500}, {"a.py": "x = " + "+".join(["1"] * 5000)}, {"a.txt": "hello"}])
def test_odd_input_gives_a_report_without_tools(files):
    report, found, manifest = scan_files(files, "odd")
    assert (found.tools, manifest, report.verdict) == ([], [], "REVIEW") and "NO_TOOLS_FOUND" in {reason.code for reason in report.reasons}


def test_a_crash_in_one_tool_is_a_reason_for_that_tool_only(monkeypatch):
    original = flow.Flow.x_Call

    def fails(self, node, act):
        if act.function is not None and act.function.name == "load":
            raise KeyError("analyzer bug")
        return original(self, node, act)

    monkeypatch.setattr(flow.Flow, "x_Call", fails)
    found = profile(TWO)
    broken, fine = found.tool("first"), found.tool("second")
    assert not broken.followed and broken.not_followed[0].startswith("ANALYSIS_FAILED server: KeyError [behind:") and "server.first" in broken.reachable and broken.observed.unresolved_calls
    assert fine.followed and fine.reachable


def test_a_failure_while_recording_is_a_reason_too(monkeypatch):
    monkeypatch.setattr(scanner, "checks_of", lambda *_: 1 / 0)
    item = profile(TWO).tool("first")
    assert not item.followed and item.not_followed[0].startswith("ANALYSIS_FAILED first: ZeroDivisionError [behind:") and item.reachable


def test_the_step_limit_keeps_what_was_reached(monkeypatch):
    from plumbline.static import reach
    code = TWO.replace("    return load(a)", "    load(a)\n" + "".join(f"    x{n} = a + '{n}'\n" for n in range(400)) + "    return x1")
    monkeypatch.setattr(reach, "STEPS_PER_TOOL", 300)
    item = profile(code).tool("first")
    assert not item.followed and item.not_followed[0].startswith("SIZE_LIMIT") and "server.first" in item.reachable and [path.operation for path in item.paths] == ["fs_read"]


def test_recursion_ends():
    item = tool('''
    def walk(p, depth):
        for child in Path(p).iterdir():
            walk(child, depth + 1)
        return other(p)
    def other(p):
        return walk(p, 0) if p else None
    @mcp.tool()
    def tree(root: str):
        return walk(root, 0)
    ''')
    assert ("root", "fs_read") in {(path.argument, path.operation) for path in item.paths} and set(item.reachable) == {"server.tree", "server.walk", "server.other"}


def test_profiles_can_always_be_stored():
    report, found, manifest = scan('@mcp.tool(description="odd \\ud800 text")\ndef f(x: str):\n    open("/srv/\\udc00")\n    return "a text that is long enough and holds \\ud800 a lone surrogate"\n')
    assert CapabilityProfile.model_validate_json(found.model_dump_json().encode("utf-8")) == found
    json.dumps(manifest, ensure_ascii=False).encode("utf-8")
    report.model_dump_json().encode("utf-8")


# ---------------------------------------------------------------- the two ways in, and determinism

def test_a_folder_and_its_files_give_the_same_result(tmp_path):
    files = {"server.py": HEAD + TWO, "pkg/__init__.py": "", "pkg/b.py": "X = 1\n", "requirements.txt": "httpx\n"}
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_text(text, encoding="utf-8", newline="\n")
    assert scan_server(tmp_path, "demo") == scan_files(files, "demo") and files_hash(files) == source_hash(tmp_path)


def test_scanned_code_is_never_run(tmp_path):
    marker = tmp_path / "ran"
    scan({"server.py": HEAD + f"open({str(marker)!r}, 'w')\n@mcp.tool()\ndef f(x: str):\n    return x\n"})
    assert not marker.exists()


def test_the_result_does_not_depend_on_the_hash_seed():
    code = "import sys; sys.path[:0] = ['tests', '.']\nfrom test_static_tools import CHAIN, LOW\nfrom test_static_checks import BASE\nfrom static_helpers import profile\nprint(profile(CHAIN, LOW).model_dump_json(), profile(BASE).model_dump_json())"
    results = {subprocess.run([sys.executable, "-c", code], cwd=ROOT, env={"PYTHONHASHSEED": seed, "PATH": "", "PYTHONDONTWRITEBYTECODE": "1"}, capture_output=True, text=True, check=True).stdout for seed in ("0", "1", "77")}
    assert len(results) == 1 and results.pop().strip()
