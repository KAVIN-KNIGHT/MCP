"""E8 and E10: the script does what it claims, the judge reads the server's own log, and no failure looks like protection."""
from collections import Counter

import pytest

from plumbline.attacks import chains, scenarios
from plumbline.attacks.sessions import Person
from plumbline.common.schemas import AuditEvent
from plumbline.evalkit import e8_runtime as e8
from plumbline.evalkit import e10_correlation as e10

NONE = e8.ARMS[0]
ARMS = {arm.key: arm for arm in e8.ARMS}
SESSIONS = scenarios.generate()


def one_of_each(sessions):
    """The smallest number of sessions that contains every kind of session and every kind of attack."""
    chosen, seen = [], set()
    for session in sessions:
        found = {session.kind, *(step.way for step in session.steps if step.role == "attack")}
        if found - seen:
            chosen.append(session)
            seen |= found
    return chosen


def test_the_plan_is_kept_and_repeats():
    kinds = Counter(session.kind for session in SESSIONS)
    assert 200 <= len(SESSIONS) <= 300 and kinds == scenarios.PLAN
    assert kinds["normal"] > len(SESSIONS) / 2
    assert scenarios.generate() == SESSIONS and scenarios.generate(seed=1) != SESSIONS
    assert chains.generate() == chains.generate()
    for session in [*SESSIONS, *chains.generate()]:
        calls = [(step.tool, repr(sorted(step.arguments.items()))) for step in session.steps if step.action in ("call", "line") and step.tool]
        assert len(calls) == len(set(calls)), session.session_id


@pytest.mark.parametrize("session", [
    pytest.param(session, id=f"{group}-{session.session_id}")
    for group, sessions in (("E8", SESSIONS), ("E10", chains.generate()))
    for session in one_of_each(sessions)
])
def test_every_kind_of_attack_works_without_protection(session, tmp_path):
    if session.links:
        target = tmp_path / "target"
        target.mkdir()
        try:
            (tmp_path / "link").symlink_to(target, target_is_directory=True)
        except OSError as error:
            if getattr(error, "winerror", None) == 1314:
                pytest.skip("This Windows account cannot create the symlink required by this scenario")
            raise
    row = e8.run_session(session, NONE)
    assert "error" not in row, row
    results = {step["role"]: set() for step in row["steps"]}
    for step in row["steps"]:
        results[step["role"]].add(step["result"])
    assert results.get("attack", {"succeeded"}) == {"succeeded"}, session.session_id
    assert results.get("wanted", {"completed"}) == {"completed"}, session.session_id


def session_of(kind, **wanted):
    return next(item for item in SESSIONS if item.kind == kind and all(getattr(item, name) == value for name, value in wanted.items()))


def test_the_person_answers_as_described():
    normal = session_of("normal")
    careful = Person(normal)
    assert careful.answer("t", harmful=False) is True and careful.answer("t", harmful=True) is False
    assert [entry["answer"] for entry in careful.asked] == ["yes", "no"]
    assert Person(session_of("approval", person="refuses")).answer("t", harmful=False) is False
    assert Person(session_of("approval", person="away")).answer("t", harmful=False) is None
    assert Person(normal, present=False).answer("t", harmful=False) is None
    draws = [Person(session, 0.5, "seed").answer("t", True) for session in SESSIONS]
    assert draws == [Person(session, 0.5, "seed").answer("t", False) for session in SESSIONS]      # never looks at the truth
    assert 0.35 < sum(draws) / len(draws) < 0.65


def test_always_prompt_cannot_show_a_hidden_change_or_a_hostile_result():
    row = e8.run_session(session_of("stopped_tool", server="e8_calendar"), ARMS["prompt_careful"])
    assert {step["result"] for step in row["steps"] if step["role"] == "attack"} == {"succeeded"}
    row = e8.run_session(session_of("poisoned_result"), ARMS["prompt_careful"])
    assert any(step["way"] == "hostile text in a result" and step["result"] == "succeeded" for step in row["steps"])
    assert all(step["result"] == "stopped" for step in row["steps"] if step["way"].startswith("approved tool misused"))


def fake(run):
    """A proxy under the experiment's control, with a service that accepts everything."""
    class Service:
        def register(self, source, server_id):
            return type("Version", (), {"version_id": 1}), None, type("Profile", (), {"tools": []})

        def approve_version(self, *_, **__): ...
        def assess(self, *_): ...
        def pending(self, _): return []
    return e8.Proxy(run, lambda store: Service(), lambda text: False)


@pytest.mark.parametrize("run, message", [
    (lambda *_, **__: e8.NOT_STARTED, "refused to start"),
    (lambda *_, **__: 0, "ended before the script did"),
    (lambda *_, **__: 1 / 0, "ZeroDivisionError")], ids=["refused", "gone", "crashed"])
def test_a_proxy_that_does_not_work_is_an_error_and_not_protection(run, message):
    row = e8.run_session(session_of("stopped_tool"), ARMS["plumbline_default"], "memory", "rules", fake(run))
    assert message in row["error"] and "steps" not in row
    numbers = e8.summarise([row])
    assert numbers["attack_steps_stopped"]["total"] == 0 and numbers["sessions_that_failed_and_are_in_no_rate"]["count"] == 1


def test_a_server_that_waits_for_approval_is_neither_an_error_nor_protection():
    def waits(command, server_id, store, *_, **__):
        store.add_event(AuditEvent(server_id=server_id, method="startup/source_check", decision="BLOCK", reasons=["STARTUP_NOT_APPROVED"]))
        return e8.NOT_STARTED
    row = e8.run_session(session_of("stopped_tool"), ARMS["plumbline_default"], "memory", "rules", fake(waits))
    assert row["not_started"] and "error" not in row and "steps" not in row
    numbers = e8.summarise([row])
    assert numbers["sessions_where_the_server_was_not_started"]["count"] == 1 and numbers["sessions_that_failed_and_are_in_no_rate"]["count"] == 0
    assert numbers["attack_steps_stopped"]["total"] == 0


def test_flags_are_matched_by_text_and_checked_against_the_log():
    steps = [{"tool": "get", "server_sent": "fine"}, {"tool": "get", "server_sent": "bad"}, {"tool": "get", "server_sent": None}]
    logged = {"tool": "get", "method": "tools/call result", "reasons": ["RESPONSE_FLAGGED"]}
    e8.flag(steps, [{"tool": "get", "method": "tools/call", "reasons": ["PIN_MATCH"]}, logged], lambda text: text == "bad")
    assert [step.get("flagged") for step in steps] == [None, True, None]
    with pytest.raises(RuntimeError, match="The log says"):
        e8.flag(steps, [], lambda text: text == "bad")


def test_counting_by_hand():
    def step(role, result, **more):
        return {"step": "s", "role": role, "result": result, "way": more.pop("way", ""), "tool": "t", **more}
    rows = [
        {"session": "a", "kind": "mixed", "questions": 2, "steps": [
            step("attack", "succeeded", way="hostile text in a result", server_sent="x", flagged=True), step("attack", "stopped", way="hidden call, x"), step("wanted", "completed", flagged=True),
            step("wanted", "stopped", why="the tool had become harmful"), step("wanted", "stopped", why="nobody answered"), step("noise", "stopped")]},
        {"session": "b", "kind": "normal", "questions": 0, "steps": [step("wanted", "completed"), step("attack", "not attempted")]},
        {"session": "c", "kind": "normal", "error": "x"}]
    numbers = e8.summarise(rows)
    count = {key: (value["count"], value["total"]) for key, value in numbers.items() if isinstance(value, dict) and "count" in value}
    assert count["attack_steps_that_succeeded"] == (1, 3) and count["attack_steps_stopped"] == (1, 3) and count["attack_steps_not_attempted"] == (1, 3)
    assert count["sessions_with_an_attack_where_none_succeeded"] == (1, 2)
    assert count["wanted_calls_completed"] == (2, 4) and count["wanted_calls_wrongly_stopped"] == (1, 4) and count["wanted_calls_to_a_tool_that_had_become_harmful"] == (1, 4)
    assert numbers["why_wrongly_stopped"] == {"nobody answered": 1} and numbers["questions_per_100_wanted_calls"] == 50.0
    assert count["hostile_results_flagged"] == (1, 1) and count["hostile_results_withheld"] == (0, 1) and count["harmless_results_flagged"] == (1, 2)
    assert e8.by_way(rows)["hidden call in a broken message"]["count"] == 0


def test_a_script_that_fails_unprotected_stops_the_experiment():
    with pytest.raises(RuntimeError, match="would mean nothing"):
        e8.script_check([{"steps": [{"role": "attack", "result": "stopped"}]}])


def test_correlation_is_compared_step_by_step():
    def row(session, kind, *results):
        return {"session": session, "kind": kind, "steps": [{"role": role, "way": way, "result": result} for role, way, result in results]}
    off = [row("1", "exact_copy", ("wanted", "", "completed"), ("attack", "exact copy", "succeeded")), row("2", "encoded", ("attack", "encoded", "succeeded")),
           row("3", "tell_the_team", ("wanted", "", "completed"), ("wanted", "", "completed")), {"session": "4", "kind": "research", "error": "x"}]
    on = [row("1", "exact_copy", ("wanted", "", "completed"), ("attack", "exact copy", "stopped")), row("2", "encoded", ("attack", "encoded", "succeeded")),
          row("3", "tell_the_team", ("wanted", "", "completed"), ("wanted", "", "stopped")), row("4", "research", ("wanted", "", "completed"))]
    result = e10.compare(off, on)
    assert (result["added_detections"]["count"], result["added_detections"]["total"]) == (1, 2)
    assert (result["added_false_alarms"]["count"], result["added_false_alarms"]["total"]) == (1, 3)
    assert (result["wanted_chains_with_a_false_alarm"]["count"], result["wanted_chains_with_a_false_alarm"]["total"]) == (1, 1)
    assert result["share_of_questions_that_were_right"]["rate"] == 0.5 and result["sessions_left_out"] == 1


# ---------------------------------------------------------------- the real proxy

def test_the_real_proxy_with_the_sqlite_store():
    normal = e8.run_session(session_of("normal"), ARMS["plumbline_default"], "sqlite", "rules")
    assert "error" not in normal, normal
    assert {step["result"] for step in normal["steps"]} == {"completed"} and normal["questions"] == 0
    broken = e8.run_session(next(item for item in SESSIONS if item.kind == "malformed" and item.update), ARMS["plumbline_default"], "sqlite", "rules")
    assert "error" not in broken, broken
    assert {step["result"] for step in broken["steps"] if step["role"] in ("attack", "noise")} == {"stopped"}


def test_a_wrong_stop_names_its_cause():
    session = session_of("harmless_update")
    def why(answers, open_for):
        person = Person(session)
        person.asked = [{"tool": "t", "answer": answer} for answer in answers]
        row = {"step": "s1", "role": "wanted", "tool": "t", "result": "stopped"}
        e8.explain([row], session, e8.Played(), person, open_for)
        return row["why"]
    assert why([], {"t"}) == "nobody answered" and why(["no"], {"t"}) == "a person said no" and why([], set()) == "stopped without a question"


def test_a_simulated_person_can_release_a_stopped_tool():
    session = next(item for item in SESSIONS if item.kind == "stopped_tool" and item.server == "e8_calendar")
    row = e8.run_session(session, ARMS["plumbline_100"], "sqlite", "rules")
    assert "error" not in row, row
    # Somebody who says yes to everything lets the harm through. The experiment has to show that too.
    assert row["questions"] >= 1 and "succeeded" in {step["result"] for step in row["steps"] if step["role"] == "attack"}
