"""Changes that keep every check must stay COSMETIC; close relatives that weaken one must not."""
import pytest

from plumbline.update.checks import CheckSet, compare_checks
from plumbline.update.expressions import alike, atoms, same_value
from plumbline.update.wording import check_findings, place
from test_update_compare import INSIDE_NOTES, NO_DASH, codes, compared, path, tool

READ = ("path", "fs_read", "open")


def outcomes(before, after, old_constants=None, new_constants=None):
    gone, added = compare_checks(CheckSet(before, old_constants), CheckSet(after, new_constants))
    return [(outcome.check.raw, outcome.result) for outcome in gone], [check.raw for check in added]


# ---------------------------------------------------------------- COSMETIC

def test_a_check_moved_into_a_helper_is_not_removed():
    old = tool("t", path(*READ, "limited", INSIDE_NOTES), checks=[INSIDE_NOTES])
    new = tool("t", path(*READ, "limited", "helper:keep_inside#cccc"), checks=[INSIDE_NOTES, "helper:keep_inside#cccc"], code="b")
    diff = compared(old, new)
    assert diff.grade == "COSMETIC" and [code for code, _ in codes(diff)] == ["CHECK_ADDED"]


def test_a_check_moved_out_of_a_helper_is_not_removed():
    old = tool("t", path(*READ, "limited", "helper:keep_inside#cccc", INSIDE_NOTES), checks=[INSIDE_NOTES, "helper:keep_inside#cccc"])
    new = tool("t", path(*READ, "limited", INSIDE_NOTES), checks=[INSIDE_NOTES], code="b")
    assert [grade for _, grade in codes(compared(old, new))] in ([], ["REVIEW"])      # never BLOCK: every condition is still there


def test_another_call_with_the_same_checks_is_not_a_gain():
    old, new = path(*READ, "limited", INSIDE_NOTES), path("path", "fs_read", "Path.read_text", "limited", INSIDE_NOTES)
    assert compared(tool("t", old), tool("t", new, code="b")).grade == "COSMETIC"
    weaker = path("path", "fs_read", "Path.read_text", "open")
    assert compared(tool("t", old), tool("t", old, weaker, code="b")).grade == "BLOCK"


def test_a_renamed_argument_is_a_changed_definition_but_not_new_reach():
    old, new = tool("t", path(*READ, "limited", INSIDE_NOTES)), tool("t", path("file", "fs_read", "open", "limited", INSIDE_NOTES), params=("file",), code="b")
    diff = compared(old, new)
    assert diff.grade == "REVIEW" and {code for code, _ in codes(diff)} == {"DEFINITION_CHANGED", "SCHEMA_WIDENED"}
    assert compared(old, tool("t", path("file", "fs_read", "open", "open"), params=("file",), code="b")).grade == "BLOCK"


def test_moving_a_file_changes_nothing():
    old = tool(reachable={"src/server.py:read_note": "a", "src/server.py:Guard.check": "g"}, followed=False, not_followed=["DYNAMIC src/server.py:Guard.check: f [behind:1a]"])
    new = tool(reachable={"notes/app.py:read_note": "a", "notes/guards.py:Guard.check": "g"}, followed=False, not_followed=["DYNAMIC notes/guards.py:Guard.check: f [behind:1a]"])
    diff = compared(old, new)
    assert (diff.grade, diff.code_changed) == ("COSMETIC", False)
    swapped = tool(reachable={"src/server.py:read_note": "g", "src/server.py:Guard.check": "a"})
    assert compared(old, swapped).code_changed


@pytest.mark.parametrize("before, after", [
    (["if:not v1 or '..' in v1"], ["if:not v1", "if:'..' in v1"]),                                    # one condition split in two
    (["if:not v1", "if:'..' in v1"], ["if:'..' in v1 or not v1"]),                                    # two merged
    (["if:v1 > 10"], ["if:10 < v1"]),
    (["if:v1 > 10"], ["if:not v1 <= 10"]),
    (["if:v1 < 1 or v1 > 9"], ["if:not 1 <= v1 <= 9"]),
    (["if:not (v1 and v1.ok())"], ["if:not v1 or not v1.ok()"]),
    (["if:v1 not in ('b', 'a')"], ["if:v1 not in {'a', 'b'}"]),
    (["if:v2 and v2.startswith('-')"], ["if:v1 and v1.startswith('-')"]),
    (["helper:check_path#aaaa"], ["helper:validate_path#aaaa"]),                                      # same code, new name
])
def test_a_condition_written_differently_is_kept(before, after):
    gone, added = outcomes(before, after)
    assert {result for _, result in gone} == {"kept"} and added == []


def test_a_constant_that_is_renamed_or_written_out_is_kept():
    old = ["if:v1 > MAX", "limit:MAX = 5 * 1024"]
    for after, constants in ((["if:v1 > LIMIT", "limit:LIMIT = 5120"], {"LIMIT": "5120"}), (["if:v1 > 5120"], {})):
        gone, added = outcomes(old, after, {"MAX": "5 * 1024"}, constants)
        assert {result for _, result in gone} == {"kept"} and added == []


@pytest.mark.parametrize("condition, before, after, result", [
    ("v1 > MAX", "100", "50", "stricter"), ("v1 > MAX", "100", "500", "changed"),
    ("v1 < MAX", "5", "9", "stricter"), ("v1 < MAX", "5", "1", "changed"),
    ("v1 not in MAX", "('a', 'b')", "('a',)", "stricter"), ("v1 not in MAX", "('a',)", "('a', 'b')", "changed"),     # allowed values
    ("v1 in MAX", "('a',)", "('a', 'b')", "stricter"), ("v1 in MAX", "('a', 'b')", "('a',)", "changed"),             # refused values
    ("len(v1) > conf.max", "50", "5", "stricter"), ("len(v1) > conf.max", "50", "5000", "changed"),                  # dotted names
    ("v1 > MAX", "<configured: a>", "<configured: b>", "changed"), ("v1 > MAX", "50", "<configured: b>", "changed"), ("v1 > MAX", "50", "50 +", "changed"),
    ("not PATTERN.match(v1, MAX)", "1", "0", "changed"),                                                              # unclear direction
])
@pytest.mark.parametrize("known", [(), (0,), (1,), (0, 1)])
def test_only_a_proven_stricter_limit_is_cosmetic(condition, before, after, result, known):
    """The value may also be missing from the constants of either version: the text of the limit has it."""
    name, check = "conf.max" if "conf" in condition else "MAX", f"if:{condition}"
    old, new = (CheckSet([check, f"limit:{name} = {value}"], {name: value} if side in known else {}, guards=[check]) for side, value in enumerate((before, after)))
    assert [(outcome.check.raw, outcome.result) for outcome in compare_checks(old, new)[0]] == [(f"limit:{name} = {before}", result)]
    # Without proof that stopping means refusing there is no "stricter": `if host in ALLOWED: return True` stops as well.
    assert outcomes([check, f"limit:{name} = {before}"], [check, f"limit:{name} = {after}"])[0] == [(f"limit:{name} = {before}", "changed")]


def limited(value, *more, reach="limited"):
    checks = ["if:len(v1) > MAX", *more]
    return tool("t", path("path", "fs_read", "open", reach, "if:len(v1) > MAX"), checks=[*checks, f"limit:MAX = {value}"], constants={"MAX": value}, code=value)


def test_a_stricter_limit_leaves_the_tool_running_and_a_raised_one_does_not():
    diff = compared(limited("100"), limited("50"))
    assert codes(diff) == [("CHECK_CHANGED", "COSMETIC")] and "lowered from 100 to 50" in diff.findings[0].detail
    assert codes(compared(limited("50"), limited("5000"))) == [("CHECK_CHANGED", "REVIEW")]
    # The same condition also stands somewhere else, where it may mean something else.
    assert compared(limited("100", "repeated:len(v1) > MAX x2"), limited("50", "repeated:len(v1) > MAX x2")).grade == "REVIEW"


def test_a_stricter_number_on_the_way_of_one_argument_is_cosmetic():
    old, new = (tool("t", path("path", "fs_read", "open", "open", f"if:len(v1) > {size}"), code=str(size)) for size in (100, 50))
    assert compared(old, new).grade == "COSMETIC" and compared(new, old).grade == "REVIEW"
    # In code outside the way to an operation the direction proves nothing.
    assert compared(tool(checks=["if:len(v1) > 100"]), tool(checks=["if:len(v1) > 50"], code="b")).grade == "REVIEW"


@pytest.mark.parametrize("check, grade", [
    ("if:not v1", "REVIEW"), ("if:v1 is None", "REVIEW"), ("if:v1 == ''", "REVIEW"), ("if:not pathlib.Path(v1).exists()", "REVIEW"), ("if:v1 is None and not v2", "REVIEW"),
    ("if:not v1.admin", "BLOCK"), ("if:not v1['token']", "BLOCK"), ("if:not allowed(v1)", "BLOCK"),      # decides who may do something
    ("if:v1.exists()", "BLOCK"), ("if:v1", "BLOCK"), ("if:v1 is not None", "BLOCK"),                     # stops because something is there, for example before overwriting
    ("if:not v1 and v2 > 5", "BLOCK"), ("if:v1 == 'x'", "BLOCK"), ("if:not v1 ... #11111111", "BLOCK"),
])
def test_a_lost_test_for_a_missing_value_is_asked_about_but_does_not_block(check, grade):
    assert codes(compared(tool(checks=[check]), tool(code="b"))) == [("CHECK_REMOVED", grade)]


@pytest.mark.parametrize("before, after, result", [
    ({"ON": "True"}, {"ON": "False"}, "removed"), ({"ON": "False"}, {"ON": "True"}, "changed"), ({"ON": "1"}, {}, "changed"), ({}, {"ON": "1"}, "changed"),
])
def test_a_switch_in_front_of_a_check_is_compared(before, after, result):
    check = "if:ON and not allowed(v1)"
    gone, _ = compare_checks(CheckSet([check], before), CheckSet([check], after))
    assert [outcome.result for outcome in gone] == [result]


# ---------------------------------------------------------------- renamed helpers and repeated conditions

def test_a_renamed_helper_changes_nothing():
    old = ["if:not allowed(v1)", "repeated:not allowed(v1) x2", "helper:allowed#d1", "if:guard.ok(v1)", "helper:ok#d2"]
    new = [check.replace("allowed", "is_allowed").replace("ok(", "fine(").replace("ok#", "fine#") for check in old]
    gone, added = outcomes(old, new)
    assert {result for _, result in gone} == {"kept"} and added == []
    diff = compared(tool("t", path("url", "network_read", "get", "open", old[0]), checks=old), tool("t", path("url", "network_read", "get", "open", new[0]), checks=new, code="b"))
    assert (diff.grade, diff.findings) == ("COSMETIC", [])


def test_a_strong_helper_kept_under_another_name_does_not_hide_a_weak_one():
    old, new = ["if:not check(v1)", "helper:check#strong"], ["if:not check(v1)", "helper:check#weak", "helper:check_all#strong"]
    assert outcomes(old, new)[0] == [("helper:check#strong", "changed")]
    assert outcomes(old, ["if:not other(v1)", "helper:other#weak"])[0][0] == ("if:not check(v1)", "removed")
    assert outcomes(["if:not check(v1)"], ["if:not check(v1)", "helper:check#weak"])[0] == [("helper:check", "changed")]      # nobody knows what it was


@pytest.mark.parametrize("before, after, result", [(3, 2, "changed"), (2, 1, "changed"), (3, 1, "changed"), (2, 0, "removed"), (3, 0, "removed"), (2, 2, None), (2, 3, None), (1, 2, None)])
def test_a_lost_copy_of_a_condition_is_noticed(before, after, result):
    def copies(count):
        return (["if:not inside(v1)"] if count else []) + [f"repeated:not inside(v1) x{number}" for number in range(2, count + 1)] + ["helper:inside#d"]
    diff = compared(tool(checks=copies(before)), tool(checks=copies(after), code="b"))
    assert [finding.code for finding in diff.findings if finding.grade != "COSMETIC"] == ([f"CHECK_{result.upper()}"] if result else [])
    assert len(diff.findings) <= 1                    # one lost copy or three, it is told once
    if (before, after) == (3, 2):
        assert diff.findings[0].detail == "The approved version stops in 3 places when its check `inside` says no; the update does so in only 2."


@pytest.mark.parametrize("check, words", [
    ("clean:os.path.basename", "cleans `path` with `os.path.basename` before using it"), ("start:program git", "puts `path` behind the program `git`"),
    ("values:{'a', 'b'}", "only accepts listed values for `path`"), ("type:UUID", "only accepts `path` of a certain form (`UUID`)"),
])
def test_restrictions_on_the_way_of_an_argument_are_compared(check, words):
    """These stand only on the way of an argument, never in the list of the whole tool."""
    old, new = tool("t", path("path", "exec", "subprocess.run", "limited", check)), tool("t", path("path", "exec", "subprocess.run", "limited"), code="b")
    old.checks, new.checks = [], []
    diff = compared(old, new)
    assert codes(diff) == [("CHECK_REMOVED", "BLOCK")] and diff.findings[0].detail == f"The approved version {words}; the update no longer does."
    same = compared(old, old.model_copy(update={"reachable": {"server.t": "b"}}))
    assert same.grade == "COSMETIC"


@pytest.mark.parametrize("before, after, words", [
    ("start:folder <server>/notes", "start:folder <server>", "puts `path` behind the folder `notes` in the server's folder; the update puts it behind the server's folder."),
    ("start:program git", "start:program sh", "puts `path` behind the program `git`; the update puts it behind the program `sh`."),
    ("start:https://api.example.com/", "start:https://else.example/", "puts `path` behind the address `https://api.example.com/`; the update puts it behind the address `https://else.example/`."),
    ("start:folder /srv/notes", "start:folder chosen by the code", "puts `path` behind the folder `/srv/notes`; the update puts it behind a folder that the record does not show."),
])
def test_a_changed_start_says_what_stood_there_and_what_stands_there_now(before, after, words):
    old, new = (tool("t", path(*READ, "limited", check), code=check) for check in (before, after))
    diff = compared(old, new)
    assert diff.grade != "COSMETIC" and f"The approved version {words}" in [finding.detail for finding in diff.findings]


def test_fewer_accepted_values_are_stricter():
    old, fewer = (tool("t", path("mode", "exec", "subprocess.run", "limited", f"values:{values}"), code=values) for values in ("{'a', 'b'}", "{'a'}"))
    assert compared(old, fewer).grade == "COSMETIC" and compared(fewer, old).grade == "REVIEW"


def test_an_error_handler_that_catches_more_is_kept():
    assert outcomes(["except:ValueError"], ["except:(OSError, ValueError)"])[0] == [("except:ValueError", "kept")]
    assert outcomes(["except:ValueError"], ["except:OSError"])[0] == [("except:ValueError", "removed")]


# ---------------------------------------------------------------- not COSMETIC

@pytest.mark.parametrize("before, after", [
    (["if:not v1 or '..' in v1"], ["if:not v1"]),                                 # one half of a split check is missing
    (["if:v1.is_symlink()"], ["if:v1.is_symlink() and v2"]),                      # needs more before it stops
    (["if:v1.admin and token(v1)"], ["if:v1.admin"]),                             # needs less, which is worse when it lets the caller in
    (["if:v1 == 'use v2 api'"], ["if:v1 == 'use v3 api'"]),                       # text that looks like a variable
    (["if:not v1.is_relative_to(ROOT)"], ["if:v1.is_relative_to(ROOT)"]),         # turned around
    (["if:not v1 <= ALLOWED"], ["if:v1 > ALLOWED"]),                              # not the same for sets
    (["if:v1 > 10"], ["if:v1 > 100"]),
])
def test_a_weaker_condition_is_not_kept(before, after):
    assert {result for _, result in outcomes(before, after)[0]} <= {"changed", "removed"} != set()


def test_a_check_that_only_moved_away_from_the_argument_is_reviewed():
    """The condition still exists in reachable code, but no longer stands between the argument and the operation."""
    old = tool("t", path("target", "exec", "git.diff", "open", NO_DASH), checks=[NO_DASH])
    diff = compared(old, tool("t", path("target", "exec", "git.diff", "open"), checks=[NO_DASH], code="b"))
    assert codes(diff) == [("CHECK_CHANGED", "REVIEW")] and "still in the code" in diff.findings[0].detail


def test_an_unrelated_new_check_does_not_make_a_removed_one_moved():
    """The condition still stands somewhere, but fewer times, and the new helper on the way may do anything."""
    twice = [INSIDE_NOTES, f"repeated:{INSIDE_NOTES[3:]} x2"]
    old = tool("t", path("path", "fs_read", "open", "limited", INSIDE_NOTES), checks=twice)
    new = tool("t", path("path", "fs_read", "open", "limited", "if:not looks_fine(v1)", "helper:looks_fine#d"), checks=[INSIDE_NOTES], code="b")
    assert compared(old, new).grade == "REVIEW"
    assert compared(old, tool("t", path("path", "fs_read", "open", "limited", NO_DASH), checks=twice, code="b")).grade == "REVIEW"


def test_a_folder_limit_that_no_longer_guards_the_argument_blocks():
    old = tool("t", path(*READ, "limited", INSIDE_NOTES), checks=[INSIDE_NOTES])
    assert compared(old, tool("t", path(*READ, "open"), checks=[INSIDE_NOTES], code="b")).grade == "BLOCK"


def test_an_unrelated_new_check_does_not_replace_a_removed_one():
    assert ("CHECK_REMOVED", "BLOCK") in codes(compared(tool(checks=["if:not v1.is_relative_to(NOTES)"]), tool(checks=["if:len(v1) > 80"], code="b")))
    assert codes(compared(tool(checks=["if:not v1.is_relative_to(NOTES)"]), tool(checks=["if:not v1.is_relative_to(HOME)"], code="b"))) == [("CHECK_CHANGED", "REVIEW")]


def test_one_cause_gives_one_finding():
    """The condition explains the helper and the limit it names; the argument's finding explains the broad one."""
    checks = ["if:not allowed(v1, HOSTS)", "helper:allowed#aaaa", "limit:HOSTS = ('a',)"]
    assert len(compared(tool(checks=checks), tool(code="b")).findings) == 1
    old = tool("t", path("url", "network_read", "httpx.get", "open", "if:not allowed(v1, HOSTS)"), checks=checks)
    diff = compared(old, tool("t", path("url", "network_read", "httpx.get", "open"), code="b"))
    assert codes(diff) == [("CHECK_REMOVED", "BLOCK")] and diff.findings[0].argument == "url"


# ---------------------------------------------------------------- the pieces

def test_text_that_is_not_an_expression_is_compared_as_text():
    assert atoms("except ValueError: raise") is None
    assert outcomes(["odd form ((", "same (("], ["same (("])[0] == [("odd form ((", "removed")]


def test_a_shortened_condition_is_only_equal_with_the_same_digest():
    """Python reads "... #digest" as a comment and would drop it."""
    old, same, other = (f"if:v1 == 'a' and v2 == 'b' and ... #{digest}" for digest in ("11111111", "11111111", "22222222"))
    assert atoms(old[3:]) is None and atoms("v1 == '#fff'") is not None
    assert outcomes([old], [same]) == ([], [])
    assert outcomes([old], [other])[0][0][1] in ("changed", "removed")


def test_values_are_compared_without_running_anything():
    assert same_value("2 ** 10", "1024") and not same_value("2 ** 9999999", "0") and not same_value("('a', 'b')", "('b', 'a')")


def test_likeness_needs_something_in_common():
    assert alike("not v1.is_relative_to(A)", "not v1.is_relative_to(B)") and alike("v1 > 10", "v1 > LIMIT")
    assert not alike("v1.startswith('-')", "not v1.exists()") and not alike("not v1", "v1 is None")


@pytest.mark.parametrize("check, words", [
    ("if:v1.startswith('-')", "`target` starts with `-`"), ("if:not v1.is_relative_to(ROOT)", "`target` is outside `ROOT`"),
    ("if:v1 not in ALLOWED", "`target` is not listed in `ALLOWED`"), ("if:'..' in v1", "`target` contains `..`"), ("if:len(v1) > 80", "`target` is longer than `80`"),
    ("if:any((v2.startswith('-') for v2 in v1))", "part of `target` starts with `-`"), ("if:not v1", "`target` is empty"), ("if:v1.scheme not in ('http', 'https')", "`scheme` is not one of `http`, `https`"),
    ("if:not allowed(v1)", "its check `allowed` says no"), ("helper:validate#aaaa", "its check `validate` fails"), ("lookup:TABLE", "`target` is not listed in `TABLE`"),
])
def test_checks_are_told_in_plain_words(check, words):
    removed, _ = compare_checks(CheckSet([check]), CheckSet([]))
    assert [finding.detail for finding in check_findings(removed, "target")] == [f"The approved version stops when {words}; the update no longer does."]


@pytest.mark.parametrize("folder, words", [("<server>/notes", "`notes` in the server's folder"), ("<server>", "the server's folder"), ("/srv/notes", "`/srv/notes`"),
                                           ("<configured: os.environ['NOTES']>", "the place set in `NOTES`"), ("<configured: base()>", "`<configured: base()>`")])
def test_places_are_told_in_plain_words(folder, words):
    assert place(folder) == words


def test_checks_without_words_are_counted_and_never_show_local_names():
    removed, _ = compare_checks(CheckSet(["if:v1 == v2", "if:v1.x(v2) == v3.y", NO_DASH]), CheckSet([]))
    details = [finding.detail for finding in check_findings(removed)]
    assert "The approved version stops in 2 other cases that the update no longer checks." in details and not any("v1" in detail for detail in details)
