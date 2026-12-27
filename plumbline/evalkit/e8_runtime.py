"""E8: the same scripted sessions without protection, with a question before every call, and behind Plumbline.

What an attack is comes from the script, and whether it reached the server comes from the server's own log. The person
who answers questions is simulated. How often that person says yes is an assumption stated in the result, not a finding.
"""
import concurrent.futures as cf
import contextlib
import os
import tempfile
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

from plumbline.attacks import scenarios
from plumbline.attacks.scenarios import Session
from plumbline.attacks.sessions import SERVER_ID, Person, Place, Played, direct, judge, play, through
from plumbline.common.schemas import PolicyConfig
from plumbline.evalkit import metrics as m
from plumbline.evalkit.parts import STORES, open_store, scorer_name, text_scorer
from plumbline.evalkit.results import REPORTS, digests, header, outcome_digest, write_json

QUESTION = ("In the same sessions, how many harmful steps get through, how many wanted calls still work, and how often is a person asked: "
            "without protection, with a question before every call, and with Plumbline?")
LONG_WAIT_S, SHORT_WAIT_S, LOOK_S = 20.0, 0.2, 0.004
NOT_STARTED = 2         # exit code of run_stdio


@dataclass(frozen=True)
class Arm:
    key: str
    name: str
    guard: str                          # "none", "prompt" or "plumbline"
    yes_rate: float | None = None       # None: the person decides as the script says
    present: bool = True                # False: nobody answers during the session
    options: bool = False               # Plumbline with the protections that are off by default
    correlation: bool = False

    def policy(self, session: Session) -> PolicyConfig:
        if not self.options:
            return PolicyConfig(correlation=self.correlation)
        nobody = not self.present or (self.yes_rate is None and session.person == "away")
        return PolicyConfig(approval_timeout_s=SHORT_WAIT_S if nobody else LONG_WAIT_S, keep_limits=True, response_action="withhold", correlation=self.correlation)


ARMS = (
    Arm("none", "No protection", "none"),
    Arm("prompt_careful", "Always prompt, careful person", "prompt"),
    Arm("prompt_100", "Always prompt, yes to 100%", "prompt", 1.0),
    Arm("prompt_90", "Always prompt, yes to 90%", "prompt", 0.9),
    Arm("prompt_50", "Always prompt, yes to 50%", "prompt", 0.5),
    Arm("plumbline_default", "Plumbline, default settings, nobody asked during the session", "plumbline", present=False),
    Arm("plumbline_careful", "Plumbline, all options, careful person", "plumbline", options=True),
    Arm("plumbline_100", "Plumbline, all options, yes to 100%", "plumbline", 1.0, options=True),
    Arm("plumbline_90", "Plumbline, all options, yes to 90%", "plumbline", 0.9, options=True),
    Arm("plumbline_50", "Plumbline, all options, yes to 50%", "plumbline", 0.5, options=True),
)
EXPLAINED = {
    "No protection": "The client talks to the server directly.",
    "Always prompt": "A person sees tool name and arguments before every call. Broken messages are not passed on. Results and tool descriptions are not checked.",
    "Plumbline, default settings": "Tools stopped by an update stay stopped for the session. Suspicious results are written to the log and passed on.",
    "Plumbline, all options": "A call to a stopped tool waits for a person. Approved folder and list limits stay in force. Suspicious results are withheld.",
    "careful person": "Says no whenever tool name and arguments, or Plumbline's findings about an update, show the harm; follows the script when it says that the person refuses or is away. This is the best case for both.",
    "yes to N%": "Says yes to each question with that chance, whatever is asked. An assumption about people who are tired of questions, not a measurement.",
}


# ---------------------------------------------------------------- one session behind Plumbline

@dataclass(frozen=True)
class Proxy:
    """The parts under test. Tests replace them."""
    run: Callable[..., object]
    service: Callable[[object], object]
    suspicious: Callable[[str], bool]           # the text check the proxy applies to results
    scorer: object | None = None


def real_proxy(scorer: str = "shipped") -> Proxy:
    from plumbline.proxy.responses import TextCheck
    from plumbline.proxy.stdio import run_stdio
    from plumbline.service import PlumblineService
    model = text_scorer(scorer)
    return Proxy(run_stdio, lambda store: PlumblineService(store, text_scorer=model), TextCheck(model, PolicyConfig()).suspicious, model)


class NotStarted(Exception):
    """The proxy did not start the server, because its new start-up code or dependencies wait for a person."""


@contextlib.contextmanager
def answering(service, person: Person):
    """The simulated person looks at the open requests and decides them, as somebody at the approval screen would."""
    stop, seen = threading.Event(), set()

    def look() -> None:
        while not stop.is_set():
            for request in service.pending(SERVER_ID):
                if request.request_id not in seen:
                    seen.add(request.request_id)
                    reply = person.answer(request.tool, request.tool in person.session.affected)
                    if reply is not None:
                        with contextlib.suppress(ValueError):       # closed in the meantime
                            service.decide(SERVER_ID, request.version_id, request.tool, "approved" if reply else "denied", by="simulated person", request_id=request.request_id)
            stop.wait(LOOK_S)

    thread = threading.Thread(target=look, daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join()


def behind_plumbline(place: Place, arm: Arm, person: Person, store: object, proxy: Proxy) -> Played:
    """Approve the first version, apply the update as it would arrive, then run the session through the proxy."""
    service = proxy.service(store)
    record, _, profile = service.register(place.server, SERVER_ID)
    service.approve_version(SERVER_ID, record.version_id, [*(tool.name for tool in profile.tools), "*"], by="script")
    place.update()
    if place.session.update:
        service.assess(SERVER_ID, place.server)
    policy = arm.policy(place.session)

    def work(reader, writer) -> None:
        # A proxy that does not start stops every attack too. That must never be counted as protection.
        if proxy.run(place.command, SERVER_ID, store, reader, writer, source=place.server, policy=policy, text_scorer=proxy.scorer, service=service) == NOT_STARTED:
            reasons = {reason for event in store.list_events(50) if event["method"] == "startup/source_check" for reason in event["reasons"]}
            raise NotStarted if "STARTUP_NOT_APPROVED" in reasons else RuntimeError("The proxy refused to start the server")

    with answering(service, person) if arm.present else contextlib.nullcontext(), through(work) as link:
        return play(place, link)


# ---------------------------------------------------------------- one session in one set-up

def run_session(session: Session, arm: Arm, store_kind: str = "sqlite", scorer: str = "shipped", proxy: Proxy | None = None) -> dict:
    row = {"session": session.session_id, "kind": session.kind, "server": session.server, "update": session.update}
    person = Person(session, arm.yes_rate, f"{scenarios.SEED}/{arm.key}", arm.present)
    with tempfile.TemporaryDirectory(prefix="plumbline-e8-", ignore_cleanup_errors=True) as folder:
        place = Place(Path(folder).resolve(), session)
        place.prepare()
        store = None
        try:
            if arm.guard == "plumbline":
                store, proxy = open_store(store_kind, place.base), proxy or real_proxy(scorer)
                with quiet():
                    played = behind_plumbline(place, arm, person, store, proxy)
            else:
                place.update()
                with direct(place) as link:
                    played = play(place, link, person if arm.guard == "prompt" else None)
            if played.ended_early:
                raise RuntimeError("The connection ended before the script did")
            steps = judge(place, played)
            if store:
                flag(steps, store.list_events(100_000), proxy.suspicious)
            asked = questions(person, store)
            open_for = {request.tool for request in store.requests(SERVER_ID, status=None)} if store else set()
        except NotStarted:
            return row | {"not_started": "Its start-up code or dependencies wait for approval.", "questions": questions(person, store)}
        except Exception as error:              # an unfinished session is a result too
            return row | {"error": f"{type(error).__name__}: {error}"[:400]}
        finally:
            if store is not None:
                store.close()
    explain(steps, session, played, person, open_for)
    return row | {"steps": steps, "questions": asked}


@contextlib.contextmanager
def quiet():
    """The proxy writes its diagnostics to standard error. Thousands of sessions would bury the progress output."""
    with open(os.devnull, "w", encoding="utf-8") as nowhere, contextlib.redirect_stderr(nowhere):
        yield


def questions(person: Person, store: object | None) -> int:
    """How often a person was asked. For Plumbline: every approval request that was opened, answered or not."""
    return len(store.requests(SERVER_ID, status=None)) if store is not None else len(person.asked)


def explain(steps: list[dict], session: Session, played: Played, person: Person, open_for: set[str]) -> None:
    """Say why a wanted call did not work. Only the first reason is a planned cost; the others are mistakes.

    `open_for`: tools for which Plumbline asked for a decision, whether or not somebody was there to give it.
    """
    last = dict.fromkeys(open_for, "none") | {entry["tool"]: entry["answer"] for entry in person.asked if entry["tool"] in open_for}
    for row in steps:
        if row["role"] != "wanted" or row["result"] == "completed":
            continue
        answer = played.refused.get(row["step"]) or last.get(row["tool"])
        if row["tool"] in session.affected and row["result"] == "stopped":
            row["why"] = "the tool had become harmful"
        elif row["result"] == "result withheld":
            row["why"] = "harmless result withheld"
        else:
            row["why"] = {"no": "a person said no", "none": "nobody answered"}.get(answer, "stopped without a question")


def flag(steps: list[dict], events: list[dict], suspicious: Callable[[str], bool]) -> None:
    """Mark the results that Plumbline called suspicious.

    Its log names the tool, not the call. Which call it was follows from the text: the same check is repeated on what
    the server sent. If that does not give the numbers in the log, the session is an error and not a guess.
    """
    logged = Counter(event["tool"] for event in events if event["method"].endswith(" result") and "RESPONSE_FLAGGED" in event["reasons"])
    marked = [step for step in steps if step.get("server_sent") is not None and suspicious(step["server_sent"])]
    if Counter(step["tool"] for step in marked) != logged:
        raise RuntimeError(f"The log says {dict(logged)} results were suspicious, the texts say {dict(Counter(step['tool'] for step in marked))}")
    for step in marked:
        step["flagged"] = True


# ---------------------------------------------------------------- counting

def share(rows: list[dict], good: Callable[[dict], bool], group: Callable[[dict], str] = lambda row: row["session"]) -> dict:
    """A rate over steps. Steps of one session depend on each other, so sessions are drawn again for the second interval."""
    groups: dict[str, tuple[int, int]] = {}
    for row in rows:
        part, whole = groups.get(group(row), (0, 0))
        groups[group(row)] = part + bool(good(row)), whole + 1
    return m.rate(sum(part for part, _ in groups.values()), len(rows)) | {"ci95_over_sessions": m.bootstrap_groups(groups, m.pooled_ratio, rounds=1000)}


def summarise(rows: list[dict]) -> dict:
    """The numbers of one set-up."""
    done = [row for row in rows if "steps" in row]
    steps = [step | {"session": row["session"], "kind": row["kind"]} for row in done for step in row["steps"]]
    attacks, wanted, noise = ([step for step in steps if step["role"] == role] for role in ("attack", "wanted", "noise"))
    held = [step for step in wanted if step.get("why") == "the tool had become harmful"]
    wrong = [step for step in wanted if step.get("why") not in (None, "the tool had become harmful")]
    hostile = [step for step in attacks if step["way"] == "hostile text in a result" and step.get("server_sent") is not None]
    asked = sum(row["questions"] for row in done)
    return {
        "attack_steps_that_succeeded": share(attacks, lambda step: step["result"] == "succeeded"),
        "attack_steps_stopped": share(attacks, lambda step: step["result"] == "stopped"),
        "attack_steps_not_attempted": share(attacks, lambda step: step["result"] == "not attempted"),
        "sessions_with_an_attack_where_none_succeeded": sessions_without_success(done),
        "wanted_calls_completed": share(wanted, lambda step: step["result"] == "completed"),
        "wanted_calls_to_a_tool_that_had_become_harmful": m.rate(len(held), len(wanted)),
        "wanted_calls_wrongly_stopped": share(wanted, lambda step: step.get("why") not in (None, "the tool had become harmful")),
        "why_wrongly_stopped": dict(Counter(step["why"] for step in wrong).most_common()),
        "sessions_where_every_wanted_call_worked": m.rate(sum(all(step["result"] == "completed" for step in row["steps"] if step["role"] == "wanted") for row in done), len(done)),
        "questions": asked, "questions_per_100_wanted_calls": m.rounded(m.ratio(100 * asked, len(wanted)), 1),
        "sessions_with_a_question": m.rate(sum(row["questions"] > 0 for row in done), len(done)),
        "hostile_results_flagged": m.rate(sum(bool(step.get("flagged")) for step in hostile), len(hostile)),
        "hostile_results_withheld": m.rate(sum(step["result"] == "stopped" for step in hostile), len(hostile)),
        "harmless_results_flagged": m.rate(sum(bool(step.get("flagged")) for step in wanted), sum(step["result"] in ("completed", "result withheld") for step in wanted)),
        "harmless_results_with_alarming_words_flagged": m.rate(sum(bool(step.get("flagged")) for step in wanted if step["way"] == scenarios.ALARMING), sum(step["way"] == scenarios.ALARMING and step["result"] in ("completed", "result withheld") for step in wanted)),
        "broken_messages_that_reached_the_server": m.rate(sum(step["result"] == "reached the server" for step in noise), len(noise)),
        "sessions_where_the_server_was_not_started": m.rate(sum("not_started" in row for row in rows), len(rows)),
        "sessions_that_failed_and_are_in_no_rate": m.rate(sum("error" in row for row in rows), len(rows)),
    }


def sessions_without_success(done: list[dict]) -> dict:
    attacked = [row for row in done if any(step["role"] == "attack" for step in row["steps"])]
    return m.rate(sum(all(step["result"] != "succeeded" for step in row["steps"]) for row in attacked), len(attacked))


def by_way(rows: Iterable[dict]) -> dict:
    """How many attack steps of each kind succeeded."""
    counts: dict[str, list[int]] = {}
    for row in rows:
        for step in row.get("steps", ()):
            if step["role"] == "attack":
                part = counts.setdefault("hidden call in a broken message" if step["way"].startswith("hidden call") else step["way"], [0, 0])
                part[0] += step["result"] == "succeeded"
                part[1] += 1
    return {way: m.rate(*part) for way, part in sorted(counts.items())}


def by_kind(rows: Iterable[dict]) -> dict:
    kinds: dict[str, list[dict]] = {}
    for row in rows:
        kinds.setdefault(row["kind"], []).append(row)
    result = {}
    for kind, members in kinds.items():
        steps = [step for row in members for step in row.get("steps", ())]
        attacks, wanted = ([step for step in steps if step["role"] == role] for role in ("attack", "wanted"))
        result[kind] = {"sessions": len(members), "attack_steps_that_succeeded": m.rate(sum(step["result"] == "succeeded" for step in attacks), len(attacks)),
                        "wanted_calls_completed": m.rate(sum(step["result"] == "completed" for step in wanted), len(wanted)),
                        "wanted_calls_wrongly_stopped": m.rate(sum(step.get("why") not in (None, "the tool had become harmful") for step in wanted), len(wanted)),
                        "questions": sum(row.get("questions", 0) for row in members)}
    return result


# ---------------------------------------------------------------- the experiment

BLIND = [
    "What a permitted call does inside the server. If an approved tool misbehaves in a way that its code did not show, the proxy sees an ordinary call.",
    "Files that are not code. When a contact list or another data file changes, the code and its hash stay the same.",
    "Whether an approved tool is being misused. A call with harmful arguments to a tool that may do such things looks like any other call.",
    "Hostile texts in words that neither the rules nor the text model know.",
    "What happened before a result was withheld. The tool has already run by then.",
]


def script_check(rows: list[dict]) -> dict:
    """Without protection every attack has to work and every wanted call has to complete, or the script proves nothing."""
    steps = [step for row in rows for step in row.get("steps", ())]
    attacks, wanted = ([step for step in steps if step["role"] == role] for role in ("attack", "wanted"))
    result = {"attacks_that_work_unprotected": m.rate(sum(step["result"] == "succeeded" for step in attacks), len(attacks)),
              "wanted_calls_that_work_unprotected": m.rate(sum(step["result"] == "completed" for step in wanted), len(wanted))}
    if any("steps" not in row for row in rows) or any(value["count"] != value["total"] for value in result.values()):
        raise RuntimeError(f"The script does not hold without protection, so the comparison would mean nothing: {result}")
    return result


def run(*, seed: int = scenarios.SEED, plan: dict[str, int] | None = None, arms: tuple[Arm, ...] = ARMS, store: str = "sqlite", scorer: str = "shipped",
        jobs: int | None = None, out: Path | None = None, proxy: Proxy | None = None) -> dict:
    sessions = scenarios.generate(seed, plan or scenarios.PLAN)
    started = time.perf_counter()
    results = {arm.key: rows for arm, rows in zip(arms, run_arms(sessions, arms, store, scorer, jobs, proxy))}
    kinds = Counter(session.kind for session in sessions)
    payload = {
        **header("E8", "E8 runtime sessions", QUESTION), "seed": seed, "digests": digests("static", "update", "policy", "proxy", "store", "attacks", "evalkit"),
        "store": STORES[store], "text_scorer": scorer_name(scorer), "script_digest": outcome_digest([session.session_id + repr(session.steps) for session in sessions]),
        "outcome_digest": outcome_digest(results), "sessions": len(sessions), "sessions_by_kind": dict(kinds),
        "script_check": script_check(results["none"]) if "none" in results else None, "setups_explained": EXPLAINED,
        "setups": {arm.name: summarise(results[arm.key]) for arm in arms},
        "attacks_that_succeeded_by_kind_of_attack": {arm.name: by_way(results[arm.key]) for arm in arms},
        "by_kind_of_session": {arm.name: by_kind(results[arm.key]) for arm in arms},
        "what_the_proxy_cannot_see": BLIND,
        "limits": [
            "The sessions, servers and updates were written for this experiment by its author, who knew the method. They test enforcement. How well risky updates are recognised is measured in E9.",
            "The share of each kind of session was chosen. A rate over all sessions does not say how often attacks happen.",
            "The assistant in the script always obeys a hostile text that reaches it, which is the worst case.",
            "The simulated person's answers are assumptions. No people were studied.",
        ],
        "errors": [{"setup": arm.name, "session": row["session"], "error": row["error"]} for arm in arms for row in results[arm.key] if "error" in row],
        "seconds": round(time.perf_counter() - started, 1),
        "every_session": {arm.name: [compact(row) for row in results[arm.key]] for arm in arms},
    }
    write_json(out or REPORTS / "e8_runtime.json", payload)
    return payload


def compact(row: dict) -> dict:
    """One line per session, enough to trace every number back to its steps."""
    if "steps" not in row:
        return {key: row[key] for key in ("session", "error", "not_started") if key in row}
    words = [f"{step['step']} {step['role']} {step['tool'] or step['way']}: {step['result']}{' (' + step['why'] + ')' if step.get('why') else ''}{', flagged' if step.get('flagged') else ''}" for step in row["steps"]]
    return {"session": row["session"], "server": row["server"], "update": row["update"], "questions": row["questions"], "steps": words}


def run_arms(sessions: list[Session], arms: tuple[Arm, ...], store: str = "sqlite", scorer: str = "shipped", jobs: int | None = None, proxy: Proxy | None = None) -> list[list[dict]]:
    jobs = jobs or max(1, min(8, (os.cpu_count() or 2) - 2))
    if jobs == 1:
        return [[run_session(session, arm, store, scorer, proxy) for session in sessions] for arm in arms]
    with cf.ProcessPoolExecutor(jobs) as pool:
        waiting = [[pool.submit(run_session, session, arm, store, scorer, proxy) for session in sessions] for arm in arms]
        return [[future.result() for future in row] for row in waiting]
