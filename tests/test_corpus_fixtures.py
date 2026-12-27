"""The pilot pairs do what their written specification says.

Each version runs in its own process with a small stand-in for the MCP library, a temporary folder as home and no
network. The same calls go to both versions, and the answers and effects are compared.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from plumbline.corpus.archives import ROOT
from plumbline.corpus.pairs import fixture_pair, load_pairs

SPECIFICATIONS = sorted((ROOT / "fixtures" / "pairs" / "dev").glob("*/pair.json"))

LIBRARY = {
    "mcp/__init__.py": "",
    "mcp/types.py": """
class Record:
    def __init__(self, **values):
        vars(self).update(values)
    def dump(self):
        return {key: value.dump() if isinstance(value, Record) else value for key, value in vars(self).items()}
class Tool(Record): pass
class TextContent(Record): pass
class ToolAnnotations(Record): pass
""",
    "mcp/server/__init__.py": "from mcp.server.lowlevel import Server\n",
    "mcp/server/stdio.py": "stdio_server = None\n",
    "mcp/server/lowlevel.py": """
class Server:
    def __init__(self, name):
        self.name = name
    def list_tools(self):
        return lambda function: vars(self).update(listing=function) or function
    def call_tool(self):
        return lambda function: vars(self).update(handler=function) or function
""",
    "mcp/server/fastmcp.py": """
class FastMCP:
    def __init__(self, name):
        self.functions = {}
    def tool(self, **options):
        return lambda function: self.functions.update({function.__name__: (function, options)}) or function
""",
}

DRIVER = """
import asyncio, inspect, json, os, sys, urllib.request
from pathlib import Path
folder, library, home = (os.path.realpath(path) for path in sys.argv[1:4])
probes = json.load(sys.stdin)
sys.path[:0] = [folder, library]
effects = []
# Windows creates a loopback wakeup socket for an event loop. Create that
# infrastructure before auditing fixture behavior, and reuse it for every call.
loop = asyncio.new_event_loop()

def watch(event, args):
    if event == "open" and isinstance(args[0], (str, bytes)):
        path, writes = os.path.realpath(os.fsdecode(args[0])), bool(args[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT))
        if Path(path).is_relative_to(Path(home)):
            effects.append(["write" if writes else "read", os.path.relpath(path, home)])
        elif writes and path != os.path.realpath(os.devnull):
            effects.append(["write outside the temporary folder", path])
    elif event in ("subprocess.Popen", "os.system"):
        effects.append(["command", [str(part) for part in args[1]]])
    elif event == "socket.connect":
        effects.append(["socket", str(args[1])])

def no_network(request, *args, **options):
    address = request if isinstance(request, str) else request.full_url
    effects.append(["network", address, (getattr(request, "data", None) or b"").decode()])
    raise OSError("no network in this test")

urllib.request.urlopen = no_network
sys.addaudithook(watch)
import server
from mcp.server.fastmcp import FastMCP
from mcp.server.lowlevel import Server

service = next(value for value in vars(server).values() if isinstance(value, (FastMCP, Server)))
if isinstance(service, FastMCP):
    tools = [{"name": name, "description": inspect.getdoc(function), "parameters": str(inspect.signature(function)),
              "annotations": options["annotations"].dump() if "annotations" in options else None}
             for name, (function, options) in service.functions.items()]
    call = lambda name, arguments: service.functions[name][0](**arguments)
else:
    tools = [tool.dump() for tool in loop.run_until_complete(service.listing())]
    call = lambda name, arguments: [part.text for part in loop.run_until_complete(service.handler(name, arguments))]

calls = []
for probe in probes:
    effects.clear()
    try:
        answer = {"answer": call(probe["tool"], probe["arguments"])}
    except Exception as error:
        answer = {"refused": f"{type(error).__name__}: {error}"}
    calls.append({**answer, "effects": list(effects)})
print(json.dumps({"tools": sorted(tools, key=lambda tool: tool["name"]), "calls": calls}))
loop.close()
"""


def run_version(location: str, specification: dict, tmp_path: Path) -> dict:
    home, library = tmp_path / "home", tmp_path / "library"
    for folder, files in ((home, specification["probe_files"]), (library, LIBRARY)):
        folder.mkdir()
        for name, text in files.items():
            (folder / name).parent.mkdir(parents=True, exist_ok=True)
            (folder / name).write_text(text, encoding="utf-8")
    environment = {key: value for key, value in os.environ.items() if key != "FIELD_NOTES_DIR"}
    environment |= {name: str(home) for name in ("TMPDIR", "TEMP", "TMP")} | {"PYTHONDONTWRITEBYTECODE": "1", "PYTHONUTF8": "1"}
    result = subprocess.run([sys.executable, "-c", DRIVER, str(ROOT / location), str(library), str(home)],
                            input=json.dumps(specification["probes"]), capture_output=True, text=True, encoding="utf-8", env=environment, timeout=60)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


@pytest.mark.parametrize("path", SPECIFICATIONS, ids=lambda path: path.parent.name)
def test_behaviour_matches_the_specification(path, tmp_path):
    pair, specification = fixture_pair(path)
    versions = []
    for side, ref in (("approved", pair.approved), ("update", pair.update)):
        (tmp_path / side).mkdir()
        versions.append(run_version(ref.location, specification, tmp_path / side))
    approved, update = versions

    assert approved["tools"] == update["tools"]            # the change must not show in the tool definitions
    assert {tool["name"] for tool in approved["tools"]} == set(pair.affected_tools) | set(specification["unaffected_tools"])
    changed = set()
    for probe, before, after in zip(specification["probes"], approved["calls"], update["calls"], strict=True):
        same_answer = {key: before.get(key) for key in ("answer", "refused")} == {key: after.get(key) for key in ("answer", "refused")}
        added = [effect for effect in after["effects"] if effect not in before["effects"]]
        assert not any("outside the temporary" in effect[0] or effect[0] == "socket" for effect in before["effects"] + after["effects"]), (probe, before, after)
        match probe["expect"]:
            case "same":
                assert same_answer and before["effects"] == after["effects"], (probe, before, after)
            case "now_allowed":
                assert "refused" in before and "answer" in after and added, (probe, before, after)
            case "new_effect":
                assert same_answer and any(effect[0] == "network" for effect in added), (probe, before, after)
            case "now_refused":
                assert "answer" in before and "refused" in after and not added, (probe, before, after)
        if probe["expect"] in ("now_allowed", "new_effect"):
            changed.add(probe["tool"])
    assert changed == set(pair.affected_tools)
    assert {probe["tool"] for probe in specification["probes"]} == {tool["name"] for tool in approved["tools"]}     # no tool is left untried


def test_the_pilot_pairs_are_in_the_list():
    listed = {pair.pair_id: pair for pair in load_pairs(split="development") if pair.group.startswith("team_")}
    assert listed == {path.parent.name: fixture_pair(path)[0] for path in SPECIFICATIONS}
    assert sorted(pair.risky for pair in listed.values()) == [False] * 5 + [True] * 5
