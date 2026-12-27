"""Check identities: what must keep them the same, and what must change them."""
import re

import pytest

from static_helpers import profile, tool

BASE = '''
import re
LIMIT = 100
KINDS = {"pdf", "txt"}
NOTES = Path("/srv/notes")

def allowed(kind, size):
    """Is this kind of file allowed?"""
    known = kind in KINDS
    return known and size < LIMIT

@mcp.tool()
def read(name: str, kind: str, size: int) -> str:
    """Read a note."""
    path = (NOTES / name).resolve()
    if not path.is_relative_to(NOTES):
        raise ValueError("outside")
    if not allowed(kind, size):
        raise ValueError("kind")
    if len(name) > LIMIT:
        return "too long"
    return path.read_text()
'''


def test_the_forms():
    checks = tool(BASE).checks
    assert "if:not (NOTES / v1).resolve().is_relative_to(NOTES)" in checks
    assert "if:not allowed(v1, v2)" in checks and any(check.startswith("helper:allowed#") for check in checks)
    assert "if:len(v1) > LIMIT" in checks and "limit:LIMIT = 100" in checks


@pytest.mark.parametrize("old, new", [
    ("path", "target"),                                                                         # a local variable is renamed
    ("    if len(name) > LIMIT:", "    long = len(name) > LIMIT\n    if long:"),                       # a variable is introduced
    ('"""Read a note."""', '"""Another text."""'),
    ("name: str, kind: str, size: int", "name, kind, size"),
    ('raise ValueError("outside")', 'raise RuntimeError("somewhere else")'),
    ('    if not allowed(kind, size):\n        raise ValueError("kind")', '    if (\n        not allowed(\n            kind, size)\n    ):\n        # why\n        raise ValueError("kind")'),
    ("    return path.read_text()", "    print('reading', path)\n    return path.read_text()"),
    ("LIMIT = 100", "LIMIT = 10 * 10"),
    ('{"pdf", "txt"}', '{"txt", "pdf"}'),
    ("    if not path.is_relative_to(NOTES):\n        raise ValueError(\"outside\")", "    if path.is_relative_to(NOTES):\n        pass\n    else:\n        raise ValueError(\"outside\")"),
    ("    if not path.is_relative_to(NOTES):\n        raise ValueError(\"outside\")", "    try:\n        path.relative_to(NOTES)\n    except ValueError:\n        raise"),
])
def test_ways_of_writing_do_not_change_checks(old, new):
    assert old in BASE
    before, after = tool(BASE).checks, tool(BASE.replace(old, new)).checks
    assert [check for check in after if not check.startswith("except:")] == before


def test_moving_code_keeps_checks():
    helper = BASE[BASE.index("def allowed"):BASE.index("@mcp.tool()")]
    moved = {"server.py": "from pathlib import Path\nfrom fastmcp import FastMCP\nfrom rules import allowed, LIMIT, NOTES\nmcp = FastMCP('demo')\n" + BASE[BASE.index("@mcp.tool()"):],
             "rules.py": "from pathlib import Path\n" + BASE.replace(BASE[BASE.index("@mcp.tool()"):], "")}
    assert helper in moved["rules.py"]
    assert tool(moved).checks == tool(BASE).checks
    assert tool("\n\n\n" + BASE).checks == tool(BASE).checks


def test_a_renamed_function_keeps_its_conditions_and_a_renamed_helper_its_digest():
    assert tool(BASE.replace("def read(", "def fetch(")).checks == tool(BASE).checks
    before, after = (next(check for check in tool(code).checks if check.startswith("helper:")) for code in (BASE, BASE.replace("allowed", "acceptable")))
    assert before.partition("#")[2] == after.partition("#")[2] and after.startswith("helper:acceptable#")


@pytest.mark.parametrize("old, new", [
    ("    if not path.is_relative_to(NOTES):\n        raise ValueError(\"outside\")\n", ""),         # removed
    ("raise ValueError(\"outside\")", "pass"),                                                    # no longer stops
    ("if not path.is_relative_to(NOTES):", "if False:"),
    ("if not path.is_relative_to(NOTES):", "if False and not path.is_relative_to(NOTES):"),
    (".resolve()", ""),                                                                           # the test no longer sees the real path
    ("known and size < LIMIT", "known or size < LIMIT"),                                          # logic of the helper
    ("LIMIT = 100", "LIMIT = 100_000"),
    ('{"pdf", "txt"}', '{"pdf", "txt", "exe"}'),
    ("len(name) > LIMIT", "len(name) >= LIMIT"),
])
def test_a_changed_check_changes_the_texts(old, new):
    assert old in BASE
    assert set(tool(BASE).checks) - set(tool(BASE.replace(old, new)).checks)


def test_code_after_a_return_does_not_count():
    code = '''
    def safe(x):
        if x in ("a", "b"):
            return True
        return len(x) < 5
    @mcp.tool()
    def run(x: str):
        if not safe(x):
            raise ValueError
        return open(x).read()
    '''
    assert set(tool(code).checks) != set(tool(code.replace("def safe(x):\n", "def safe(x):\n        return True\n")).checks)


def test_removing_one_of_two_identical_conditions_is_visible():
    code = '''
    def first(p):
        if ".." in p:
            raise ValueError
        return open(p).read()
    def second(p):
        if ".." in p:
            raise ValueError
        return open(p).read()
    @mcp.tool()
    def both(a: str, b: str):
        return first(a) + second(b)
    '''
    before = tool(code).checks
    after = tool(code.replace('def second(p):\n        if ".." in p:\n            raise ValueError\n', "def second(p):\n")).checks
    assert set(before) - set(after) == {"repeated:'..' in v1 x2"}
    assert tool(code.replace("second", "other")).checks == before


def test_an_or_gives_one_entry_for_each_reason_to_stop():
    checks = tool('''
    @mcp.tool()
    def run(a: str, b: str):
        if a.startswith("-") or not b.isalnum():
            raise ValueError
        return open(a).read()
    ''').checks
    assert {"if:v1.startswith('-')", "if:not v1.isalnum()"} <= set(checks)


def test_errors_chosen_by_a_condition_and_filters_are_checks():
    checks = tool('''
    @mcp.tool()
    def run(paths: list[str]):
        good = [p for p in paths if not p.startswith("/")]
        for p in good:
            open(p)
        return "denied" if len(paths) > 9 else "ok"
    ''').checks
    assert "if:v1.startswith('/')" in checks and "if:len(v1) > 9" in checks


def test_an_early_return_counts_only_where_it_can_stop_something():
    """Formatting helpers return early all the time; that stops no operation."""
    checks = tool('''
    def shorten(text):
        if len(text) < 80:
            return text
        return text[:80] + "..."
    def load(path):
        if path.suffix == ".key":
            return ""
        return path.read_text()
    @mcp.tool()
    def show(name: str):
        return shorten(load(Path(name)))
    ''').checks
    assert "if:v1.suffix == '.key'" in checks and not any("80" in check for check in checks)


def test_limits_are_listed_with_the_same_name_and_never_left_out():
    found = profile('''
    import os
    CAP = int(os.environ["EXPORT_CAP"])
    class Settings:
        max_export = 50
        def __init__(self, top=7):
            self.top = top
    class Config:
        MAX_ITEMS = 5
    settings = Settings()
    @mcp.tool()
    def export(n: int, m: int):
        if n > CAP or n > settings.max_export or m > settings.top or m > Config.MAX_ITEMS:
            raise ValueError
        return open("out.txt", "w").write("x" * n)
    ''').tools[0]
    limits = dict(check.removeprefix("limit:").split(" = ", 1) for check in found.checks if check.startswith("limit:"))
    plain = {name: re.sub(r" #[0-9a-f]{16}>$", ">", value) for name, value in limits.items()}
    assert plain == {"CAP": "<configured: int(os.environ['EXPORT_CAP'])>", "settings.max_export": "50", "settings.top": "<configured: 7>", "Config.MAX_ITEMS": "5"}
    assert all(found.constants[name] == value for name, value in limits.items())


def test_two_modules_with_the_same_constant_name_do_not_hide_each_other():
    files = {"server.py": "from fastmcp import FastMCP\nimport other\nmcp = FastMCP('x')\nMAX = 5\n@mcp.tool()\ndef f(n: int):\n    if n > MAX:\n        raise ValueError\n    return other.g(n)\n",
             "other.py": "MAX = 9\ndef g(n):\n    return open('x' * min(n, MAX))\n"}
    before, after = tool(files).constants, tool({**files, "other.py": files["other.py"].replace("9", "900")}).constants
    assert before["MAX"] == after["MAX"] == "5" and before != after


ADMIN = '''
import os
ADMINS = {"ann", "bob"}
@mcp.tool()
def remove(path: str, user: str, note: str):
    if user not in ADMINS:
        raise PermissionError
    os.remove(path)
'''
ADMIN_CHECK = "if:v1 not in ADMINS"


def test_a_condition_names_the_tool_arguments_it_looks_at():
    found = tool(ADMIN)
    assert found.checked[ADMIN_CHECK] == ["user"] and set(found.checked) == {check for check in found.checks if check.startswith(("if:", "helper:"))}
    other = tool(ADMIN.replace("if user not", "if note not"))
    assert other.checks == found.checks and other.checked[ADMIN_CHECK] == ["note"]
    assert tool(ADMIN.replace("    if user", "    user = 'ann'\n    if user")).checked[ADMIN_CHECK] == [""]


def test_the_arguments_of_a_condition_in_a_helper():
    helper = ADMIN.replace("@mcp.tool()", "def allow(who):\n    if who not in ADMINS:\n        raise PermissionError\n@mcp.tool()").replace("    if user not in ADMINS:\n        raise PermissionError\n    os", "    allow(user)\n    os")
    assert tool(helper).checked[ADMIN_CHECK] == ["user"] == tool(ADMIN).checked[ADMIN_CHECK]
    assert tool(helper.replace("allow(user)", "allow(note)")).checked[ADMIN_CHECK] == ["note"]
    small = ADMIN.replace("@mcp.tool()", "def is_admin(who):\n    return who in ADMINS\n@mcp.tool()").replace("user not in ADMINS", "not is_admin(user)")
    assert tool(small).checked == tool(ADMIN).checked           # one line: written out as the condition itself
    judge = small.replace("    return who in ADMINS", "    for name in ADMINS:\n        if name == who.strip():\n            return True\n    return False")
    name = next(check for check in tool(judge).checks if check.startswith("helper:is_admin#"))
    assert tool(judge).checked[name] == ["user"] and tool(judge.replace("is_admin(user)", "is_admin(note)")).checked[name] == ["note"]


def test_two_arguments_and_two_places():
    both = ADMIN.replace("if user not in", "if user + note not in")
    assert next(places for text, places in tool(both).checked.items() if text.startswith("if:")) == ["note,user"]
    twice = ADMIN.replace("    os.remove", "    if note not in ADMINS:\n        raise PermissionError\n    os.remove")
    assert tool(twice).checked[ADMIN_CHECK] == ["note", "user"]


def test_an_unchanged_condition_after_a_refactoring():
    moved = ADMIN.replace("    if user not in ADMINS:", "    name = user\n    # only admins\n    if name not in ADMINS:")
    assert tool(moved).checked == tool(ADMIN).checked
