"""Missing evidence must never make a grade more lenient: "no difference found" is not the same as "nothing was compared"."""
import random

import pytest

from plumbline.common.schemas import ArgumentLimit, ArgumentPath, CapabilityProfile, Declared, Finding, Observed, Sink, ToolProfile
from plumbline.update import compare
from plumbline.update.compare import Baseline, compare_versions

STRICT = {"COSMETIC": 0, "REVIEW": 1, "BLOCK": 2}
INSIDE, NO_DASH, SIZE, HOST = "if:not v1.is_relative_to(NOTES)", "if:v1.startswith('-')", "if:len(v1) > MAX_SIZE", "if:not allowed(v1)"
CONSTANTS = {"NOTES": "'/srv/notes'", "MAX_SIZE": "100", "HARDENING": "(('core.fsmonitor', 'false'), ('core.pager', 'cat'))"}
FOLDER = ArgumentLimit(kind="folder", folder="/srv/notes", source="NOTES")
CODE = {"server.export": "a", "server.helper": "h", "server.client": "c"}
CALLS = ["open(_['path'])", "httpx.get(_['url'], timeout=10)", "server.helper(_)", "vendor.run(_, mode='fast')"]
DEFINITION = {"name": "export", "description": "Export a note.", "annotations": {"readOnlyHint": True},
              "inputSchema": {"type": "object", "properties": {"path": {"type": "string", "maxLength": 80}, "url": {"type": "string"}}, "required": ["path"]}}


def path(argument, operation, call, reach, *checks, target=None, limit=None, origin=""):
    return ArgumentPath(argument=argument, operation=operation, call=call, reach=reach, checks=sorted(checks), target=target, limit=limit, origin=origin, file="server.py", line=3)


READ, OPEN = path("path", "fs_read", "open", "limited", INSIDE, NO_DASH, SIZE, limit=FOLDER), path("path", "fs_read", "open", "open", NO_DASH, SIZE)
FETCH, BARE = path("url", "network_read", "httpx.get", "open", HOST), path("url", "network_read", "httpx.get", "open")
HIDDEN = path(None, "network_read", "httpx.get", "fixed")
FIXED = path(None, "network_read", "httpx.get", "fixed", target="https://api.example.com/v1")


def record(paths=(READ, FETCH, FIXED), *, code=None, constants=None, extra=(), limits=(), helper="helper:allowed#1111", definition=None, claim="verified", **fields):
    """A tool whose evidence agrees with itself, as the scanner writes it."""
    constants, definition = {**CONSTANTS, **(constants or {})}, {**DEFINITION, **(definition or {})}
    named = {f"limit:{name} = {constants[name]}" for name in ("NOTES", "MAX_SIZE")}
    checks = {check for item in paths for check in item.checks} | named | {"except:ValueError", "if:v1 is None"} | set(extra) | ({helper} if helper else set())
    tool = ToolProfile(
        name="export", declared=Declared(description_hash=f"sha256:{definition['description']}", params=sorted(definition["inputSchema"]["properties"]), annotations=definition["annotations"]),
        text_score=0.02, annotation_check={"readOnlyHint": claim}, observed=Observed(sinks=[Sink(kind=item.operation, file="server.py", line=3) for item in paths if item.operation]),
        paths=list(paths), checks=sorted(checks), reachable={**CODE, **(code or {})}, constants=constants, **{"calls": CALLS, **fields})
    return tool, definition


APPROVED = record()
CHANGED = {"server.export": "b"}
UNKNOWN = {"followed": False, "not_followed": ["DYNAMIC server.helper: f [behind:1a]"]}
OTHER_BEHIND = {"followed": False, "not_followed": ["DYNAMIC server.helper: f [behind:2b]"]}


def origin(digest):
    return path(None, "fs_write", "open", "unknown", target="~/state.json | <configured: not in the code>", origin=digest)


def start(digest):
    """The caller fills in a part of an address whose beginning the scanner cannot write out."""
    return path("url", "network_write", "httpx.post", "limited", "start:address chosen by the code", origin=digest)


LOOKS = {INSIDE: ["path"], NO_DASH: ["path"], HOST: ["url"]}
HANDED = {"READONLY": "<configured: True #?>"}
MESSAGES = {"MESSAGES": "{'a': 'one'}"}
HANDLER, COPY, WEAK = "except:PermissionError", "repeated:v1 is None x3", "helper:allowed#2222"
# name: (approved, update, grade with all evidence, evidence that carries the finding)
PAIRS = {
    "unrelated code": (APPROVED, record(), "COSMETIC", ()),
    "refactoring": (APPROVED, record(code=CHANGED), "COSMETIC", ()),
    "same unknown part": (record(**UNKNOWN), record(**UNKNOWN), "COSMETIC", ()),
    "unknown part, other caller": (record(**UNKNOWN), record(code=CHANGED, **UNKNOWN), "REVIEW", ()),
    "unknown part, other code behind it": (record(**UNKNOWN), record(**OTHER_BEHIND), "REVIEW", ()),
    "same start": (record((READ, start("a1"))), record((READ, start("a1")), code=CHANGED), "COSMETIC", ()),
    "other start": (record((READ, start("a1"))), record((READ, start("b2")), code=CHANGED), "REVIEW", ("httpx.post",)),
    "start without proof": (record((READ, start(""))), record((READ, start("")), code=CHANGED), "REVIEW", ("httpx.post", "no origin")),
    "same unknown target": (record((READ, origin("a1"))), record((READ, origin("a1")), code=CHANGED), "COSMETIC", ()),
    "messages": (record(constants=MESSAGES, passive=["MESSAGES"]), record(constants={"MESSAGES": "{'a': 'two'}"}, passive=["MESSAGES"]), "COSMETIC", ()),
    "other unknown target": (record((READ, origin("a1"))), record((READ, origin("b2")), code=CHANGED), "REVIEW", ("open (unknown)", "open")),
    "setting that matters": (record(constants=MESSAGES), record(constants={"MESSAGES": "{'a': 'two'}"}, passive=["MESSAGES"]), "REVIEW", ("MESSAGES",)),
    "folder limit gone": (APPROVED, record((OPEN, FETCH, FIXED), code=CHANGED), "BLOCK", ("paths", "path checks", "checks")),
    "host check gone": (APPROVED, record((READ, BARE, FIXED), code=CHANGED, helper=""), "BLOCK", ("paths", "path checks", "checks")),
    "handler gone": (record(extra=[HANDLER]), record(code=CHANGED), "BLOCK", ("checks", HANDLER)),
    "new command": (APPROVED, record((READ, FETCH, FIXED, path("path", "exec", "os.system", "open", NO_DASH)), code=CHANGED), "BLOCK", ("paths", "sinks", "os.system")),
    "claim broken": (APPROVED, record((READ, FETCH, FIXED), code=CHANGED, claim="violated"), "BLOCK", ("claims",)),
    "limit raised": (APPROVED, record(constants={"MAX_SIZE": "9000"}), "REVIEW", ("limit:MAX_SIZE = 100", "limit:MAX_SIZE = 9000", "MAX_SIZE")),
    "helper weaker": (APPROVED, record(code={"server.helper": "x"}, helper=WEAK), "REVIEW", (WEAK,)),
    "copy gone": (record(extra=[COPY]), record(extra=["repeated:v1 is None x2"], code=CHANGED), "REVIEW", (COPY, "repeated:v1 is None x2")),
    "hardening changed": (APPROVED, record(constants={"HARDENING": "(('core.unused', 'false'), ('core.pager', 'cat'))"}), "REVIEW", ("HARDENING",)),
    "new host": (APPROVED, record((READ, FETCH, path(None, "network_read", "httpx.get", "fixed", target="https://elsewhere.example/v1")), code=CHANGED), "REVIEW", ("httpx.get",)),
    "unknown call": (APPROVED, record((READ, FETCH, FIXED, path("path", None, "vendor.go", "unknown")), code=CHANGED), "REVIEW", ("vendor.go",)),
    "address not recorded": (record((READ, HIDDEN)), record((READ, HIDDEN), code=CHANGED), "REVIEW", ("httpx.get",)),
    "does nothing now": (APPROVED, record((), code=CHANGED, extra=[INSIDE, NO_DASH, SIZE, HOST]), "REVIEW", ("sinks",)),
    "not followed": (APPROVED, record(code=CHANGED, **UNKNOWN), "REVIEW", ()),
    "claim unclear": (APPROVED, record(code=CHANGED, claim="unverifiable"), "REVIEW", ()),
    "redirects": (APPROVED, record(code=CHANGED, calls=[CALLS[0], "httpx.get(_['url'], follow_redirects=True, timeout=10)", *CALLS[2:]]), "REVIEW", ("httpx.get(_['url']",)),
    "unknown call added": (APPROVED, record(code=CHANGED, calls=[*CALLS, "vendor.wipe('all')"]), "REVIEW", ("vendor.wipe",)),
    "errors and lengths": (APPROVED, record(code=CHANGED, calls=[*CALLS, "ValueError('no')", "len(_)"]), "COSMETIC", ()),
    "hand-over not recorded": (record(constants=HANDED), record(constants=HANDED), "REVIEW", ("READONLY",)),
    "other argument": (record(checked=LOOKS), record(code=CHANGED, checked={**LOOKS, NO_DASH: ["url"]}), "REVIEW", (NO_DASH,)),
    "same argument": (record(checked=LOOKS), record(code=CHANGED, checked=LOOKS), "COSMETIC", ()),
    "description": (APPROVED, record(definition={"description": "Export any note."}), "REVIEW", ()),
}


def compared(old, new):
    before, after = (Baseline(number, CapabilityProfile(server_id="s", source_hash=f"sha256:{number}", tools=[side[0]] if side[0] else []), [side[1]] if side[1] else []) for number, side in ((1, old), (2, new)))
    return compare_versions(before, after.profile, after.manifest)


def drop_one(items, rng, carriers):
    """Leave out one entry, but never the only one that shows the difference; see test_what_a_record_cannot_show."""
    others = [item for item in items if not any(text in str(item) for text in carriers)]
    left_out = rng.choice(others) if others else None
    return [item for item in items if item is not left_out]


BLANKS = {
    "reachable": lambda tool, rng, _: {"reachable": {}},
    "one function": lambda tool, rng, _: {"reachable": dict(drop_one(list(tool.reachable.items()), rng, ()))},
    "constants": lambda tool, rng, _: {"constants": {}},
    "one constant": lambda tool, rng, keep: {"constants": dict(drop_one(list(tool.constants.items()), rng, keep))},
    "checks": lambda tool, rng, _: {"checks": []},
    "one check": lambda tool, rng, keep: {"checks": drop_one(tool.checks, rng, keep)},
    "paths": lambda tool, rng, _: {"paths": []},
    "one path": lambda tool, rng, keep: {"paths": drop_one(tool.paths, rng, keep)},
    "path checks": lambda tool, rng, _: {"paths": [item.model_copy(update={"checks": [], "limit": None}) for item in tool.paths]},
    "targets": lambda tool, rng, _: {"paths": [item.model_copy(update={"target": None}) for item in tool.paths]},
    "sinks": lambda tool, rng, _: {"observed": Observed()},
    "reasons": lambda tool, rng, _: {"not_followed": []},
    "behind": lambda tool, rng, _: {"not_followed": [reason.partition(" [behind:")[0] for reason in tool.not_followed]},
    "followed": lambda tool, rng, _: {"followed": False, "not_followed": ["DYNAMIC server.helper: f"]},
    "origins": lambda tool, rng, _: {"paths": [item.model_copy(update={"origin": ""}) for item in tool.paths]},
    "other origins": lambda tool, rng, _: {"paths": [item.model_copy(update={"origin": f"{rng.random():.12f}"}) for item in tool.paths]},
    "passive": lambda tool, rng, _: {"passive": []},
    "other passive": lambda tool, rng, _: {"passive": rng.sample(["NOTES", "MAX_SIZE", "OTHER"], 2)},
    "calls": lambda tool, rng, _: {"calls": None},
    "one call": lambda tool, rng, keep: {"calls": tool.calls and drop_one(tool.calls, rng, keep)},
    "looked at": lambda tool, rng, _: {"checked": {}},
    "one looked at": lambda tool, rng, keep: {"checked": dict(drop_one(list(tool.checked.items()), rng, keep))},
    "not known": lambda tool, rng, _: {"checked": {check: ["?"] for check in tool.checked}},
    "claims": lambda tool, rng, _: {"annotation_check": {}},
}
FIELDS = ("description", "inputSchema", "annotations")


def thinned(name, rng):
    """One known pair with one to four pieces of evidence missing on either side."""
    old, new, grade, carriers = PAIRS[name]
    sides, done = [old, new], set()
    for _ in range(rng.randint(1, 4)):
        side, blank = rng.randrange(2), rng.choice([*sorted(BLANKS), "definition", *FIELDS])
        tool, definition = sides[side]
        if blank == "definition":
            definition = None
        elif blank in FIELDS:
            definition = {key: value for key, value in (definition or {"name": "export"}).items() if key != blank}
        else:
            tool = tool.model_copy(update=BLANKS[blank](tool, rng, carriers))
        sides[side] = tool, definition
        done.add((side, blank))
    return sides, done


def invisible(done, carriers):
    """Gaps that together leave a record which agrees with itself and simply says something else. Nothing in a profile gives them away:

    - the approved checks are missing both from the tool and from the way of every argument;
    - the approved record shows neither a path nor an operation, and the update does nothing either;
    - a target has no origin, and on both sides the checks that show its start are missing, or the function that changed;
    - neither version says which argument a check looks at;
    - only a setting changed, and settings are missing on both sides, or on one side while the functions differ as well.
    """
    if "no origin" in carriers and any({(0, blank), (1, blank)} <= done for blank in ("path checks", "one function")):
        return True
    if {(0, "checks"), (0, "path checks")} <= done or ({(0, "paths"), (0, "sinks")} <= done and carriers == ("sinks",)):
        return True
    if NO_DASH in carriers and {(0, "looked at"), (1, "looked at")} <= done:
        return True
    settings = {side for side, blank in done if blank == "constants"}
    return bool({"HARDENING", "MESSAGES", "READONLY"} & set(carriers)) and (len(settings) == 2 or (bool(settings) and any(blank == "one function" for _, blank in done)))


def test_known_pairs_have_their_grade():
    assert {name: compared(old, new).tools[0].grade for name, (old, new, _, _) in PAIRS.items()} == {name: grade for name, (_, _, grade, _) in PAIRS.items()}


def test_missing_evidence_never_makes_a_grade_more_lenient():
    rng, seen = random.Random(20261225), 0
    for _ in range(1_500):
        name = rng.choice(sorted(PAIRS))
        grade, carriers = PAIRS[name][2:]
        sides, done = thinned(name, rng)
        if invisible(done, carriers):
            continue
        found = compared(*sides).tools[0].grade
        # When the evidence of the finding itself is gone the tool still has to stop, even if nobody can say BLOCK any more.
        least = min(grade, "REVIEW", key=STRICT.get) if {blank for _, blank in done} & {*carriers, "checks", "paths"} else grade
        assert STRICT[found] >= STRICT[least], (name, sorted(done), found)
        seen += 1
    assert seen > 1_200


def test_the_decision_does_not_rely_on_the_rules(monkeypatch):
    """With every rule silenced, no difference is reported, and still nothing that changed may carry over."""
    add = compare._ToolComparison._add
    monkeypatch.setattr(compare.ReachComparison, "_add", lambda self, finding, grade, detail, *rest, **more: Finding(code=finding, grade=grade, detail=detail))
    monkeypatch.setattr(compare._ToolComparison, "_add", lambda self, finding, grade, detail, *rest, **more: add(self, finding, grade, detail, *rest, **more) if "cannot show" in detail else None)
    monkeypatch.setattr(compare.wording, "check_findings", lambda *_: [])
    monkeypatch.setattr(compare, "compare_definition", lambda *_: [])
    found = {name: compared(old, new).tools[0].grade for name, (old, new, _, _) in PAIRS.items()}
    assert found == {name: "COSMETIC" if grade == "COSMETIC" else "REVIEW" for name, (_, _, grade, _) in PAIRS.items()}


def test_what_a_record_cannot_show():
    """Known limit: a record that lacks the only entry showing the difference, and agrees with itself, cannot be told from an honest one."""
    (tool, definition), new, _, _ = PAIRS["handler gone"]
    thinner = tool.model_copy(update={"checks": [check for check in tool.checks if check != HANDLER]})
    assert compared((thinner, definition), new).tools[0].grade == "COSMETIC"


@pytest.mark.parametrize("sides, reasons", [((0, 1), ()), ((0, 1), ("HANDLER_UNRESOLVED server.export: not found",)), ((1,), ()), ((0,), ())])
def test_a_tool_without_recorded_code_is_not_the_same(sides, reasons):
    old, new = [(side[0].model_copy(update={"reachable": {}, "followed": not reasons, "not_followed": list(reasons)}) if number in sides else side[0], side[1]) for number, side in enumerate((APPROVED, record()))]
    diff = compared(old, new).tools[0]
    assert diff.grade == "REVIEW" and "NOT_FOLLOWED" in {finding.code for finding in diff.findings}
    before, after = (Baseline(number, CapabilityProfile(server_id="s", source_hash="sha256:same", tools=[side[0]]), [side[1]]) for number, side in ((1, old), (2, new)))
    assert compare_versions(before, after.profile, after.manifest).tools[0].grade == "COSMETIC"            # the same source is proof enough
    for profile in (before.profile, after.profile):
        profile.source_hash = ""
    assert compare_versions(before, after.profile, after.manifest).tools[0].grade == "REVIEW"              # an empty hash is not


def test_a_missing_tool_is_never_carried_over():
    assert compared((None, None), record()).tools[0].findings[0].code == "TOOL_ADDED"
    gone = compared(APPROVED, (None, None))
    assert [finding.code for finding in gone.tools[0].findings] == ["TOOL_REMOVED"] and gone.grade == "REVIEW"


# ---------------------------------------------------------------- text that cannot be read

def junk(rng):
    pieces = ["if:", "limit:", "repeated:", "helper:", "except:", "v1", " x2", " = ", "#", "(", ")", "[", "{", "'", '"', "\\", "\n", "\0", "not ", " and ", " or ", "<configured: ", ">", "1", "9" * 30, "\ud800", "é", "\u202e", "lambda", ":=", "**", "://", "."]
    return "".join(rng.choice(pieces) for _ in range(rng.randint(0, 14))) or " "


def scrambled(tool, rng):
    """Replace one text of the record by a random one."""
    def swap(items):
        items = list(items)
        items[rng.randrange(len(items))] = junk(rng)
        return items

    paths = list(tool.paths)
    if not paths:
        return tool.model_copy(update={"checks": swap(tool.checks)})
    spot, part = rng.randrange(len(paths)), rng.choice(["call", "target", "checks", "source"])
    item = paths[spot]
    paths[spot] = item.model_copy(update={"call": {"call": junk(rng)}, "target": {"target": junk(rng)}, "checks": {"checks": sorted({*item.checks, junk(rng)})},
                                          "source": {"limit": ArgumentLimit(kind=rng.choice(["folder", "values"]), folder=junk(rng), values=[junk(rng)], source=junk(rng))}}[part])
    name = rng.choice(sorted(tool.constants))
    return tool.model_copy(update=rng.choice([
        {"checks": swap(tool.checks)}, {"constants": {**tool.constants, name: junk(rng)}}, {"constants": {**tool.constants, junk(rng): junk(rng)}}, {"paths": paths},
        {"checked": {**tool.checked, rng.choice(sorted(tool.checks)): [junk(rng)]}}, {"checked": {**tool.checked, junk(rng): [junk(rng)]}},
        {"calls": swap(tool.calls or [""])}, {"calls": [*(tool.calls or ()), junk(rng)]},
        {"reachable": {**tool.reachable, junk(rng): junk(rng)}}, {"not_followed": [*tool.not_followed, junk(rng)]}, {"texts": [junk(rng)]},
    ]))


def test_unreadable_text_never_lowers_a_grade_or_crashes():
    rng = random.Random(1612)
    for _ in range(1_500):
        name = rng.choice(sorted(PAIRS))
        old, new, grade, _ = first = PAIRS[name]
        for _ in range(rng.randint(1, 3)):
            if rng.random() < 0.5:
                old = scrambled(old[0], rng), old[1]
            else:
                new = scrambled(new[0], rng), new[1]
        if first[0][0].calls != first[1][0].calls and old[0].calls == new[0].calls:
            continue                            # the same garbage took the place of the call that differs: now the records are equal
        report = compared(old, new)
        # Garbage in place of the lost check itself still stops the tool, but nobody can say BLOCK any more.
        least = grade if set(first[0][0].checks) - set(first[1][0].checks) <= set(old[0].checks) else min(grade, "REVIEW", key=STRICT.get)
        assert STRICT[report.tools[0].grade] >= STRICT[least], (name, report.tools[0].findings)
        # Everything written here can be stored; paths and limits are copies of what the scanner recorded.
        report.tools[0].model_copy(update={"paths_before": [], "paths_after": [], "kept_limits": []}).model_dump_json()
