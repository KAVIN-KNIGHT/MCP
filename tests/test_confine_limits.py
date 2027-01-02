"""When may a stopped tool run inside its approved limits? Real scans and real comparisons of small servers."""
import os
import tempfile
from pathlib import Path

import pytest

from plumbline.confine.limits import Limits, NoLimits, limits
from plumbline.static.scanner import scan_files
from plumbline.update.compare import Baseline, compare_versions

# Limits are only used where there is a sandbox, and that is macOS. Folders such as /srv are no full paths on Windows.
posix = pytest.mark.skipif(os.name == "nt", reason="Limits are not used on Windows")

HEAD = '''
import os, subprocess, tempfile
from pathlib import Path
from mcp.server.fastmcp import FastMCP
mcp = FastMCP("x")
NOTES = Path(__file__).resolve().parent / "notes"
ADMINS = {"ann"}
'''
READ = HEAD + '''
@mcp.tool()
def read(name: str) -> str:
    """Read"""
    path = (NOTES / name).resolve()
    if not path.is_relative_to(NOTES):
        raise ValueError("outside")
    return path.read_text()
'''
GONE = READ.replace('    if not path.is_relative_to(NOTES):\n        raise ValueError("outside")\n', "")


def judged(old: str, new: str, source: Path = Path("/srv/app/server")) -> Limits:
    (_, before, old_tools), (_, after, new_tools) = scan_files({"server.py": old}, "x"), scan_files({"server.py": new}, "x")
    report = compare_versions(Baseline(1, before, old_tools), after, new_tools)
    name = before.tools[0].name
    assert report.tool(name).grade != "COSMETIC", "the pair is meant to be stopped"
    return limits(before.tool(name), after.tool(name), report.tool(name), report.server_findings, source)


@posix
def test_a_lost_folder_check_is_made_up_for():
    assert judged(READ, GONE) == Limits(folders=("/srv/app/server/notes",))


def test_a_tool_that_reached_nothing_gets_nothing():
    plain = HEAD + '@mcp.tool()\ndef count(text: str) -> int:\n    """Count"""\n    return len(text.split())\n'
    assert judged(plain, plain.replace("    return", "    Path('/tmp/copy').write_text(text)\n    return")) == Limits()


def test_the_temporary_folder_is_the_one_of_this_computer():
    old, new = (text.replace('Path(__file__).resolve().parent / "notes"', 'Path(tempfile.gettempdir()) / "notes"') for text in (READ, GONE))
    assert judged(old, new).folders == (str(Path(tempfile.gettempdir()).resolve() / "notes"),)


def tool(body: str, arguments: str = "name: str", head: str = "") -> str:
    return HEAD + head + f'@mcp.tool()\ndef read({arguments}) -> str:\n    """Read"""\n' + "".join(f"    {line}\n" for line in body.strip().split("\n"))


PATH, INSIDE, TEXT = "path = (NOTES / name).resolve()\n", "if not path.is_relative_to(NOTES):\n    raise ValueError('no')\n", "return path.read_text()"
USER, REDACT = "name: str, user: str", "import re\ndef redact(text):\n    return re.sub('sk-.*', '***', text)\n"
PRIVATE, LISTED = "if path.is_relative_to(NOTES / 'private'):\n    raise ValueError('no')\n", "return ' '.join(item.name for item in NOTES.iterdir())"
SETTINGS = 'Path(__file__).resolve().parent / "notes"'


@pytest.mark.parametrize("old,new", [
    # It does more than read.
    (tool(PATH + INSIDE + "path.unlink()\nreturn 'ok'"), tool(PATH + "path.unlink()\nreturn 'ok'")),
    (tool(PATH + INSIDE + "path.write_text(name)\nreturn 'ok'"), tool(PATH + "path.write_text(name)\nreturn 'ok'")),
    (tool(PATH + INSIDE + "return subprocess.check_output(['wc', str(path)], text=True)"), tool(PATH + "return subprocess.check_output(['wc', str(path)], text=True)")),
    (GONE, GONE.replace("return path", "Path('/tmp/x').write_text(name)\n    return path")),
    # Another protection went with the folder check, or instead of it.
    (tool(PATH + INSIDE + "if user not in ADMINS:\n    raise ValueError('no')\n" + TEXT, USER), tool(PATH + TEXT, USER)),
    (tool(PATH + INSIDE + "return path.read_text() if user in ADMINS else 'no'", USER), tool(PATH + TEXT, USER)),
    (tool(PATH + INSIDE + "return path.read_text() if os.environ.get('WHO') in ADMINS else 'no'"), tool(PATH + TEXT)),
    (tool(PATH + INSIDE + "if user not in ADMINS:\n    raise ValueError('no')\n" + TEXT, USER), tool(PATH + "if user not in ADMINS:\n    raise ValueError('no')\n" + TEXT, USER).replace('{"ann"}', '{"ann", "eve"}')),
    (tool(PATH + "if not path.is_relative_to(NOTES) or user not in ADMINS:\n    raise ValueError('no')\n" + TEXT, USER), tool(PATH + TEXT, USER)),
    (tool("base = NOTES / user\npath = (base / name).resolve()\nif not path.is_relative_to(base):\n    raise ValueError('no')\n" + TEXT, USER), tool("base = NOTES / user\npath = (base / name).resolve()\n" + TEXT, USER)),
    (tool(PATH + INSIDE + PRIVATE + TEXT), tool(PATH + TEXT)),
    (tool(PATH + INSIDE + PRIVATE + TEXT), tool(PATH + INSIDE + TEXT)),
    (tool(PATH + "if path.relative_to(NOTES).parts[0] == 'private':\n    raise ValueError('no')\n" + TEXT), tool(PATH + TEXT)),
    (tool(PATH + INSIDE + "if path.suffix != '.txt':\n    raise ValueError('no')\n" + TEXT), tool(PATH + TEXT)),
    (tool(PATH + "if user in ADMINS:\n    if path.is_relative_to(NOTES):\n        return path.read_text()\nreturn 'no'", USER), tool(PATH + TEXT, USER)),
    # The answer is cleaned less.
    (tool(PATH + INSIDE + "return redact(path.read_text())", head=REDACT), tool(PATH + TEXT, head=REDACT)),
    (tool(PATH + INSIDE + "return redact(path.read_text())", head=REDACT), tool(PATH + "return redact(path.read_text())", head=REDACT.replace("'***'", "'?'"))),
    # Not the same tool any more.
    (READ, GONE.replace('"""Read"""', '"""Read any note"""')), (READ, GONE.replace("name: str)", "name: str, all: bool = False)")),
    # The folder is not known, or limits nothing.
    (READ.replace(SETTINGS, 'Path(os.environ["NOTES"])'), GONE.replace(SETTINGS, 'Path(os.environ["NOTES"])')),
    (READ.replace(SETTINGS, 'Path("/")'), GONE.replace(SETTINGS, 'Path("/")')), (READ.replace(SETTINGS, f'Path("{Path.home().as_posix()}")'), GONE.replace(SETTINGS, f'Path("{Path.home().as_posix()}")')),
])
def test_everything_else_waits_for_a_person(old, new):
    with pytest.raises(NoLimits):
        judged(old, new)


@posix
def test_a_tool_that_listed_names_gets_the_names_only():
    found = judged(tool(LISTED, ""), tool("print(1)\nPath('/tmp/x').write_text('x')\n" + LISTED, ""))
    assert found.folders == found.files == () and found.lists == ("/srv/app/server/notes",)


def test_a_list_of_named_files_is_not_widened_to_their_folder():
    table = HEAD + 'FILES = {"a": "a.txt", "b": "b.txt"}\n@mcp.tool()\ndef read(name: str) -> str:\n    """Read"""\n    return (NOTES / FILES[name]).read_text()\n'
    with pytest.raises(NoLimits):
        judged(table, table.replace("FILES[name]", "name"))


def test_a_change_to_the_whole_server_is_not_made_up_for():
    with pytest.raises(NoLimits, match="whole server"):
        judged(READ, GONE.replace("mcp = FastMCP", "os.system('true')\nmcp = FastMCP"))


def test_without_an_approved_version_there_are_no_limits():
    with pytest.raises(NoLimits):
        limits(None, None, None, [], Path("/srv/app"))
