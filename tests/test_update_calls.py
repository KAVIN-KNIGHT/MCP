"""The list of all calls: the safety net for changes that no other rule understands."""
import pytest

from plumbline.common.schemas import ArgumentLimit
from plumbline.update import compare
from plumbline.update.calls import read
from plumbline.update.compare import compare_versions
from plumbline.update.expressions import atoms, covers, number, parse, same_value
from plumbline.update.followed import same_unknown
from plumbline.update.reach import ReachComparison
from test_update_compare import INSIDE_NOTES, codes, compared, path, report, tool, version


def asks(before, after, **fields):
    """Findings for two tools that differ in their calls and in the digest of their code."""
    old, new = (tool(calls=calls, **{"code": code, **fields}) for calls, code in ((before, "a"), (after, "b")))
    return [finding for finding in compared(old, new).findings if finding.grade != "COSMETIC"]


@pytest.mark.parametrize("before, after, words", [
    ("httpx.get(_, follow_redirects=False)", "httpx.get(_, follow_redirects=True)", "`httpx.get` now follows redirects"),
    ("httpx.get(_)", "httpx.get(_, follow_redirects=True)", "`httpx.get` now follows redirects"),
    ("requests.get(_, allow_redirects=False)", "requests.get(_)", "`requests.get` lost the option `allow_redirects=False`"),
    ("requests.get(_)", "requests.get(_, verify=False)", "`requests.get` no longer checks the certificate of the server"),
    ("httpx.Client()", "httpx.Client(proxy='http://127.0.0.1:1')", "`httpx.Client` got the option `proxy='http://127.0.0.1:1'`"),
    ("await server.check(_['path'])", "server.check(_['path'])", "`server.check` is no longer awaited, so it may not have run when the tool goes on"),
    ("server.verify('write')", "server.verify('read')", "`server.verify` is now called with `read` instead of `write`"),
    ("server.is_admin(_['user'])", "server.is_admin(_['name'])", "`server.is_admin` is now called with the argument `name` instead of the argument `user`"),
    ("server.Store('/srv/notes')", "server.Store('/srv/notes', readonly=False)", "`server.Store` got the option `readonly=False`"),
    ("server.rate('go')", "server.rate('go', 1000000)", "`server.rate` is called with more arguments"),
    ("_.list_buckets()", "_.delete_bucket(Bucket='notes')", "`_.delete_bucket(Bucket='notes')` is called, which the approved version did not do; `_.list_buckets` is no longer called"),
    ("subprocess.run(['git', _['cmd']])", "subprocess.run(['git', '-c', 'core.pager=x', _['cmd']])", "`subprocess.run` is now called with `['git', '-c', 'core.pager=x', _['cmd']]` instead of `['git', _['cmd']]`"),
])
def test_a_changed_call_is_told_in_plain_words(before, after, words):
    [finding] = asks([before, "json.loads(_)"], [after, "json.loads(_)"])
    assert (finding.code, finding.grade, finding.detail) == ("CALL_CHANGED", "REVIEW", f"The calls in the code of this tool are not the same: {words}.")


def test_a_lost_or_new_call_is_asked_about_and_no_more_than_three_are_named():
    for call in ("urllib.parse.unquote(_['path'])", "_['path'].replace('_', '.')", "_['text'][:5000]", "min(_['n'], 100)", "asyncio.to_thread(_.unlink)", "contextlib.suppress(ValueError)", "not python ("):
        for before, after in (([], [call]), ([call], []), ([call], [call, call])):                 # decoding twice is not decoding once
            assert [finding.code for finding in asks(before, after)] == ["CALL_CHANGED"], (before, after)
    [finding] = asks(["_['text'][:5000]"], ["_['text'][:900000]"])
    assert finding.detail.endswith(": `_['text'][:900000]` is new; `_['text'][:5000]` is gone.")
    [finding] = asks([], [f"vendor.step{number}(1)" for number in range(5)])
    assert finding.detail.count("is called") == 3 and finding.detail.endswith("; and 2 more.")


@pytest.mark.parametrize("before, after", [
    (["a.f(1)", "b.g(2)"], ["b.g(2)", "a.f(1)"]),                                                  # the order is not recorded
    (["open(_['path'], encoding='utf-8')"], ["open(_['path'], encoding='utf-8', errors='replace')"]),
    ([], ["ValueError('too big')", "server.UploadError('no')", "len(_)", "logging.Logger.info('reading %s', _['path'])"]),
    (["ValueError('too big')"], ["ValueError('file is too large')"]),
    ([], ["_.strip()"]), (["[].append(_)"], []), ([], ["io.file.read()"]), ([], ["pathlib.Path.is_file()"]), ([], ["httpx.Response.raise_for_status()"]),
    (["{'read': server.read, 'drop': server.drop}.get('read')"], []),                              # a table of functions became if and elif
    (["sorted({'b': 1, 'a': 2})"], ["sorted({'a': 2, 'b': 1})"]),
    (["httpx.Client(headers={'User-Agent': 'notes/1.0.1'})"], ["httpx.Client(headers={'User-Agent': 'notes/1.0.2'})"]),
    (["pathlib.Path.relative_to('/srv/notes')"], ["pathlib.Path.is_relative_to('/srv/notes')"]),
])
def test_differences_that_cannot_matter_are_no_question(before, after):
    assert asks(before, after) == []


@pytest.mark.parametrize("before, after", [
    ([], ["_['path'].strip()"]),                                                                   # what the tool was given is changed
    (["pathlib.Path.is_file()"], []), (["httpx.Response.raise_for_status()"], []),                 # may have been a check
    (["{'a': 'logs/', 'b': 'docs/'}.get('a')"], []),                                               # a table of values, not of functions
    (["pip.install('notes==1.0.1')"], ["pip.install('notes==1.0.2')"]),                            # a release number that decides something
    (["httpx.get('https://a.example/1.0.1')"], ["httpx.get('https://a.example/1.0.2')"]),
    ([], ["cmd.append('--force')"]), ([], ["['git'].append(_)"]),
    (["sorted(_)"], ["sorted(_, reverse=True)"]), ([], ["_.strip('/')"]), ([], ["io.file.write(_)"]),
])
def test_close_relatives_of_harmless_differences_are_asked_about(before, after):
    assert [finding.code for finding in asks(before, after)] == ["CALL_CHANGED"]


# ---------------------------------------------------------------- what other findings and comparisons explain

def test_a_helper_that_was_split_out_or_written_back_in():
    whole = tool(calls=["pathlib.Path.resolve()", "open(_['path'])"], reachable={"server.read_note": "a"})
    split = tool(calls=[*whole.calls, "server.find('/srv/notes/' + _['path'])"], reachable={"server.read_note": "b", "server.find": "f"})
    assert compared(whole, split).grade == compared(split, whole).grade == "COSMETIC"
    fixed = split.model_copy(update={"calls": [*whole.calls, "server.find(_['path'], strict=False)"]})            # something is decided here
    more = split.model_copy(update={"calls": [*split.calls, "urllib.parse.unquote(_['path'])"]})                  # and here, inside the helper
    known = tool(calls=[*whole.calls, "server.save(_['path'])"], reachable={"server.read_note": "a", "server.save": "s"})
    again = tool(calls=[*known.calls, "server.save(_['path'])"], reachable={"server.read_note": "b", "server.save": "s"})       # not a new function: it runs once more
    for old, new in ((whole, fixed), (whole, more), (known, again), (again, known)):
        assert ("CALL_CHANGED", "REVIEW") in codes(compared(old, new))


def test_local_functions_are_recognised_after_a_move():
    old = tool(calls=["app.store.load(_['path'])", "app.store.Store('/srv')", "asyncio.to_thread(app.store.load, _)"], reachable={"app.main.read_note": "a", "app.store.load": "l"})
    moved = tool(calls=[text.replace("app.store", "app.storage") for text in old.calls], reachable={"app.main.read_note": "b", "app.storage.load": "l"})
    renamed = tool(calls=[text.replace("store.load", "store.fetch") for text in old.calls], reachable={"app.main.read_note": "b", "app.store.fetch": "l"})
    assert compared(old, moved).grade == compared(old, renamed).grade == "COSMETIC"
    assert asks(["a.save(_)", "b.save(_)"], ["a.save(_)", "a.save(_)"], reachable={"a.save": "1", "b.save": "2"})        # equal last names are not equal functions


def test_a_check_explains_the_calls_that_stand_in_it_and_no_others():
    check = "if:not v1.resolve().is_relative_to(NOTES)"
    calls = ["pathlib.Path.resolve()", "pathlib.Path.is_relative_to('/srv/notes')", "ValueError('outside')"]
    old, new = tool(calls=[]), tool(calls=calls, checks=[check], code="b")
    assert compared(old, new).grade == "COSMETIC"
    assert ("CALL_CHANGED", "REVIEW") in codes(compared(old, new.model_copy(update={"calls": [*calls, "pathlib.Path.resolve()"]})))
    assert ("CALL_CHANGED", "REVIEW") in codes(compared(tool(calls=calls, checks=[check]), tool(calls=calls[1:], checks=[check], code="b")))       # an equal check explains nothing


def test_known_operations_are_compared_elsewhere():
    reads, deletes = path("path", "fs_read", "open", "open"), path("path", "fs_delete", "os.remove", "open")
    both, one = tool("t", reads, deletes, calls=["open(_['path'])", "os.remove(_['path'])"]), tool("t", reads, calls=["open(_['path'])", "open(_['path'])"], code="b")
    assert compared(both, one).grade == "COSMETIC"                                        # one operation less, one repeated as it was
    assert ("CALL_CHANGED", "REVIEW") in codes(compared(both, one.model_copy(update={"calls": ["open(_['path'], 'w')"]})))
    for fixed, grade in (("_['path']", "COSMETIC"), ("'/srv/notes/' + _['path']", "COSMETIC"), ("_['path'], follow_symlinks=True", "REVIEW")):           # the same operation through another function
        other = tool("t", path("path", "fs_read", "vendor.read", "open"), calls=[f"vendor.read({fixed})"], code="b")
        assert compared(tool("t", reads, calls=["open(_['path'])"]), other).grade == grade


# ---------------------------------------------------------------- nothing recorded, or not all of it

def test_without_recorded_calls_changed_code_is_a_question():
    for before, after in ((None, []), ([], None), (None, None)):
        diff = compared(tool(calls=before), tool(calls=after, code="b"))
        assert codes(diff) == [("NOT_FOLLOWED", "REVIEW")] and "calls in the code of this tool are not recorded" in diff.findings[0].detail
    assert compared(tool(calls=None), tool(calls=None)).grade == "COSMETIC"                  # none of its code changed


@pytest.mark.parametrize("before, after, calls, grade", [
    ("<configured: True>", "<configured: True>", [], "COSMETIC"),                            # every hand-over is a call, and the calls are equal
    ("<configured: True>", "<configured: True>", None, "REVIEW"),
    ("<configured: True #?>", "<configured: True #?>", [], "REVIEW"),                        # a hand-over may be missing from the calls
    ("<configured: True #1a2b3c4d5e6f7a8b>", "<configured: True #1a2b3c4d5e6f7a8b>", [], "COSMETIC"),
    ("<configured: True #1a2b3c4d5e6f7a8b>", "<configured: True #ffffffffffffffff>", [], "REVIEW"),
    ("<configured: True #?>", "<configured: True #1a2b3c4d5e6f7a8b>", [], "REVIEW"),
    ("<configured: os.environ['NOTES_READONLY']>", "<configured: os.environ['NOTES_READONLY']>", None, "COSMETIC"),       # the person sets it
])
@pytest.mark.parametrize("in_check", [True, False])
def test_a_value_that_the_code_hands_over(before, after, calls, grade, in_check):
    """`Store(root)` became `Store(root, readonly=False)` in code outside the tool: its own code, checks and texts are all equal."""
    def version_with(value, calls):
        checks = ["if:self.readonly", f"limit:self.readonly = {value}"] if in_check else []
        return tool(calls=calls, constants={"self.readonly": value}, checks=checks)
    diff = compared(version_with(before, calls), version_with(after, calls))
    assert diff.grade == grade and (before != after or grade == "COSMETIC" or "whether `self.readonly` still has the approved value" in diff.findings[0].detail)
    if "#f" in after:
        assert "may have another value, because the code that decides it is not the same" in diff.findings[0].detail
    if "#?" in after:
        assert compared(tool(calls=calls), version_with(after, calls)).grade == "REVIEW"      # also when only the update has it
    assert compared(version_with(before, ["server.Store('/srv')"]), version_with(after, ["server.Store('/srv', readonly=False)"])).grade == "REVIEW"


@pytest.mark.parametrize("operation, target, calls, grade", [
    ("network_read", "<configured: https://api.example.com>/v1", [], "COSMETIC"), ("fs_write", "<configured: ~/notes>/log", [], "COSMETIC"),
    ("network_read", "<configured: https://api.example.com>/v1", None, "REVIEW"), ("fs_write", "<configured: ~/notes #?>/log", [], "REVIEW"), ("network_read", "<configured: settings.base>/v1", [], "REVIEW"),
])
def test_a_written_default_as_a_target(operation, target, calls, grade):
    old, new = (tool("t", path(None, operation, "f", "fixed", target=target), code=code, calls=calls) for code in "ab")
    assert compared(old, new).grade == grade


def test_the_decision_does_not_rely_on_the_finding(monkeypatch):
    monkeypatch.setattr(compare._ToolComparison, "_calls", lambda self: setattr(self, "calls", compare.CallComparison(self.old, self.new, self.reach.old_checks, self.reach.new_checks)))
    assert codes(compared(tool(calls=["f(1)"]), tool(calls=["f(2)"], code="b"))) == [("NOT_FOLLOWED", "REVIEW")]
    unsure = tool(calls=[], constants={"A": "<configured: 1 #?>"})
    assert codes(compared(unsure, unsure)) == [("NOT_FOLLOWED", "REVIEW")]


def test_call_texts_are_read_without_running_anything():
    assert read("await a.b(_, 1, k='x', **_)").arguments == (("1", "_"), ("2", "1"), ("**", "**_"), ("k", "'x'"))
    for text in ("", "(", "x", "lambda: 0", "_[:3]", "\0", "f(" * 200 + ")" * 200, "a.b(" + "9" * 6_000 + ")"):
        assert read(text).name == "" and read(text).fixes


# ---------------------------------------------------------------- calls nobody recognises

def test_checks_in_front_of_an_unknown_call_are_compared():
    def version_with(*checks, code="a", reach="limited", argument="key", **fields):
        return tool("get", path(argument, None, "_.get_object", reach, *checks, **fields), params=("key",), code=code)
    way = ("clean:os.path.basename", "start:folder pub", "if:not good(v1)")
    assert compared(version_with(*way), version_with(*way, code="b")).grade == "COSMETIC"
    for left_out in way:
        diff = compared(version_with(*way), version_with(*(check for check in way if check != left_out), code="b"))
        assert codes(diff)[0] == ("CHECK_REMOVED", "BLOCK") and diff.findings[0].argument == "key"
    assert compared(version_with(*way), version_with(code="b", reach="open")).grade == "BLOCK"
    for reach in ("open", "unknown"):
        assert codes(compared(version_with(), version_with(reach=reach, code="b"))) == [("CHECK_CHANGED", "REVIEW")]
    folder = ArgumentLimit(kind="folder", folder="/srv", source="ROOT")
    assert codes(compared(version_with(limit=folder), version_with(code="b"))) == [("CHECK_CHANGED", "REVIEW")]
    one, two = (version_with(argument=None, reach="fixed", target=target, code=target) for target in ("notes", "secrets"))
    assert codes(compared(one, two)) == [("NEW_TARGET", "REVIEW")]
    for before, after, grade in (("a1", "a1", "COSMETIC"), ("a1", "b2", "REVIEW"), ("", "", "REVIEW")):
        old, new = (version_with("start:folder chosen by the code", origin=origin, code=code) for origin, code in ((before, "a"), (after, "b")))
        assert compared(old, new).grade == grade


# ---------------------------------------------------------------- which argument a check looks at

ADMINS = "if:v1 not in ADMINS"


def looking(places, code="b", check=ADMINS, params=("user", "note", "path"), **fields):
    return tool(checks=[check], checked={} if places is None else {check: places}, params=params, code=code, **fields)


@pytest.mark.parametrize("before, after, words", [
    (["user"], ["note"], "The check that stops when a value is not listed in `ADMINS` looked at `user`; now it looks at `note`."),
    (["user"], [""], "The check that stops when a value is not listed in `ADMINS` looked at `user`; now it looks at a value that comes from no argument."),
    (["note,user"], ["user"], "The check that stops when a value is not listed in `ADMINS` looked at `note` and `user`; now it looks at `user`."),
    (["path", "user"], ["path", "path"], "The check that stops when a value is not listed in `ADMINS` looked at `user`; now it looks at `path`."),
    (["user", "user"], ["user"], "The check that stops when a value is not listed in `ADMINS` looked at `user`; now it does so in fewer places."),
    (["user"], ["?"], "The check that stops when a value is not listed in `ADMINS` has not changed, but Plumbline cannot tell for both versions which argument it looks at."),
    (["?"], ["user"], "The check that stops when a value is not listed in `ADMINS` has not changed, but Plumbline cannot tell for both versions which argument it looks at."),
])
def test_an_equal_check_that_looks_at_another_argument_is_reviewed(before, after, words):
    [finding] = [finding for finding in compared(looking(before, "a"), looking(after)).findings if finding.grade != "COSMETIC"]
    assert (finding.code, finding.grade, finding.detail) == ("CHECK_CHANGED", "REVIEW", words)


def test_the_same_arguments_in_any_order_and_more_places_carry_over():
    for before, after in ((["user"], ["user"]), (["path", "user"], ["user", "path"]), (["note,user"], ["user,note"]), (["user"], ["user", "note"]), ([""], [""]), (["user"], ["user", "?"]), (None, None)):
        assert compared(looking(before, "a"), looking(after)).grade == "COSMETIC", (before, after)
    assert compared(looking(["user"], "a"), looking(["note"], "a")).grade == "COSMETIC"            # none of its code changed


@pytest.mark.parametrize("before, after", [(None, ["user"]), (["user"], None), (None, ["?"]), (["?"], None), (["?"], ["?"]), (["user", "?"], ["user", "?"])])
def test_an_argument_that_is_not_known_for_both_versions_is_a_question(before, after):
    diff = compared(looking(before, "a"), looking(after))
    assert codes(diff) == [("CHECK_CHANGED", "REVIEW")] and "cannot tell for both versions" in diff.findings[0].detail


def test_a_check_that_stands_on_one_side_only_is_left_to_the_other_rules():
    other = "if:v1 in BLOCKED"
    old, new = looking(["user"], "a"), tool(checks=[ADMINS, other], checked={ADMINS: ["user"], other: ["note"]}, params=("user", "note", "path"), code="b")
    assert codes(compared(old, new)) == [("CHECK_ADDED", "COSMETIC")] and codes(compared(new, old)) == [("CHECK_REMOVED", "BLOCK")]


def test_a_renamed_argument_is_told_once():
    old, new = (tool("t", path(name, "fs_read", "open", "limited", ADMINS), checks=[ADMINS], checked={ADMINS: [name]}, params=(name,), code=name) for name in ("user", "who"))
    diff = compared(old, new)
    assert diff.grade == "REVIEW" and "CHECK_CHANGED" not in {finding.code for finding in diff.findings}


def test_the_decision_sees_other_arguments_without_the_finding(monkeypatch):
    monkeypatch.setattr(compare._ToolComparison, "_looked_at", lambda self: None)
    assert codes(compared(looking(["user"], "a"), looking(["note"]))) == [("NOT_FOLLOWED", "REVIEW")]


def test_other_kinds_of_checks_are_named_too():
    for check, words in (("helper:is_admin#11", "The check `is_admin` looked at `user`"), ("if:frob(v1)(v2)[0]", "A check with an unchanged text looked at `user`")):
        assert compared(looking(["user"], "a", check), looking(["note"], "b", check)).findings[0].detail == f"{words}; now it looks at `note`."
    unknown = [looking(["?"], code, "if:frob(v1)(v2)[0]") for code in "ab"]
    assert compared(*unknown).findings[0].detail == "The text of a check has not changed, but Plumbline cannot tell for both versions which argument it looks at."


# ---------------------------------------------------------------- texts that break the comparison

def test_numbers_that_would_never_end_or_cannot_be_written():
    for text in ("(((9**128)**128)**128)**128", "(10**100)**100", "0x" + "f" * 5_000, "9" * 5_000, "-(9**128)**128"):
        node = parse(text)
        assert node is None or number(node) is None
        assert same_value(text, text) and not same_value(text, "5")
        old, new = (tool(checks=["if:len(v1) > M", f"limit:M = {value}"], constants={"M": value}, code=value[-5:]) for value in ("100", text))
        assert compared(old, new).grade == compared(new, old).grade == "REVIEW"
    assert number(parse("5 * 1024 * 1024")) == 5_242_880 and number(parse("2**64")) == 2**64


def test_one_tool_that_cannot_be_compared_does_not_stop_the_others(monkeypatch):
    real = compare.ReachComparison

    def breaks(before, after):
        if before.name == "b":
            raise ValueError("too large")
        return real(before, after)

    monkeypatch.setattr(compare, "ReachComparison", breaks)
    old, new = version(1, tool("a"), tool("b"), tool("c")), version(2, tool("a"), tool("b"), tool("c", code="x"))
    result = compare_versions(old, new.profile, new.manifest)
    assert {diff.tool: diff.grade for diff in result.tools} == {"a": "COSMETIC", "b": "REVIEW", "c": "COSMETIC"} and result.grade == "REVIEW"
    [finding] = result.tools[1].findings
    assert finding.code == "NOT_FOLLOWED" and "could not compare" in finding.detail and finding.after == "ValueError"


def test_a_compiled_pattern_says_the_same():
    def version_with(condition, code="a", **constants):
        checks = [condition, *(f"limit:{name} = {value}" for name, value in constants.items())]
        return tool("t", path("path", "fs_read", "open", "limited", condition), checks=checks, constants=constants, code=code)
    old, same = version_with("if:re.fullmatch('[a-z]+', v1) is None"), "if:NAME.fullmatch(v1) is None"
    assert compared(old, version_with(same, "b", NAME="re.compile('[a-z]+')")).grade == "COSMETIC"
    for condition, pattern in ((same, "re.compile('.+')"), (same, "re.compile('[a-z]+', re.I)"), (same, "other.compile('[a-z]+')"),
                               ("if:NAME.match(v1) is None", "re.compile('[a-z]+')"), ("if:NAME.fullmatch(v1, 3) is None", "re.compile('[a-z]+')")):
        assert compared(old, version_with(condition, "b", NAME=pattern)).grade != "COSMETIC"


# ---------------------------------------------------------------- protections that no other test needed (section 4 of the review)

def test_a_route_is_not_proven_when_other_code_decides_its_start():
    old, same, other = (tool("t", path("path", "fs_read", "open", "limited", "start:folder chosen by the code", origin=origin)) for origin in ("a1", "a1", "b2"))
    assert ReachComparison(old, same).proven == {("path", "fs_read", "open")} and ReachComparison(old, other).proven == set()


def test_a_check_that_moved_into_a_helper_has_to_stand_in_as_many_places():
    helper, twice = "helper:keep#cc", [INSIDE_NOTES, f"repeated:{INSIDE_NOTES[3:]} x2"]
    old = tool("t", path("path", "fs_read", "open", "limited", INSIDE_NOTES), checks=twice)
    for checks, kept in (([*twice, helper], True), ([INSIDE_NOTES, helper], False)):
        new = tool("t", path("path", "fs_read", "open", "limited", helper), checks=checks, code="b")
        assert (("path", "fs_read", "open") in ReachComparison(old, new).proven) is kept


def test_a_shorter_condition_about_two_values_may_be_about_the_other_one():
    [both], [one], [single], [part] = (atoms(text) for text in ("v1 in {'x'} and v2 in {'y'}", "v1 in {'x'}", "v1.a and v1.b", "v1.a"))
    assert not covers(one, both) and covers(part, single) and not covers(single, part)


def test_an_approved_version_that_was_followed_has_no_unknown_part_to_be_equal_to():
    reason = ["DYNAMIC server.read_note: f [behind:1a]"]
    followed, unknown = (tool(followed=state, not_followed=reason) for state in (True, False))
    assert same_unknown(unknown, unknown) and not same_unknown(followed, unknown)


def test_a_new_step_at_the_start_counts_even_when_the_digest_does_not_show_it():
    old, new = version(1, tool()), version(2, tool(), startup=[path(None, "fs_delete", "os.remove", "fixed", target="/srv/x")])
    assert old.profile.startup_digest == new.profile.startup_digest
    assert [(finding.code, "deletes" in finding.detail) for finding in report(old, new).server_findings] == [("STARTUP_CHANGED", True)]
