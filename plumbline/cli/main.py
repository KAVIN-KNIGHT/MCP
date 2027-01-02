"""The plumbline command line.

Readable output by default, --json for programs. Exit codes: 0 nothing to decide, 1 something needs review,
2 something is blocked or the command failed. Commands show and record what people decide; they never run a scanned
server, except `run`, which starts the command it is given.
"""
import json
import os
import sys
import traceback
from collections.abc import Iterable, Iterator
from contextlib import contextmanager, suppress
from enum import Enum
from pathlib import Path
from typing import Annotated

import typer
from typer.core import TyperGroup

from plumbline.causes import causes as shared_causes
from plumbline.cli import extras, show
from plumbline.cli.render import clean, command, count, listing, name, path_option, say, say_json, when
from plumbline.common.features import extract_fusion_features
from plumbline.common.schemas import ApprovalRequest, PolicyConfig, ToolState, VersionRecord
from plumbline.service import WHOLE_SERVER, InvalidInput, PlumblineError, PlumblineService, StoreError, UnknownRequest, UnknownVersion, shipped_text_scorer
from plumbline.store.place import IN_PROJECT, VARIABLE, default_database

REVIEW, FAILED = 1, 2
_CLICK_ERROR = next(kind for kind in typer.BadParameter.__mro__ if kind.__name__ == "ClickException")


class _Commands(TyperGroup):
    """Every failure ends with a message and exit code 2. Python's own code for a crash is 1, which means "review" here."""

    def invoke(self, ctx):
        try:
            return super().invoke(ctx)
        except (_CLICK_ERROR, typer.Exit, typer.Abort, BrokenPipeError):
            raise
        except PlumblineError as error:
            say(f"Error: {clean(error)}", err=True)
        except Exception as error:
            for line in "".join(traceback.format_exception(error)).splitlines():
                say(clean(line), err=True)
            say("Error: this is a fault in Plumbline. The lines above help to find it.", err=True)
        raise typer.Exit(FAILED)


app = typer.Typer(cls=_Commands, no_args_is_help=True, add_completion=False, pretty_exceptions_enable=False,
                  help="Checks MCP servers before use and after every update, and asks again only about tools that changed in a way that matters.")

ServerId = Annotated[str, typer.Argument(metavar="SERVER_ID", help="Name the server was stored under.")]
OptionalId = Annotated[str | None, typer.Option("--server-id", help="Name to store the server under. Default: the folder name.")]
OnlyServer = Annotated[str | None, typer.Option("--server-id", help="Only this server.")]
Source = Annotated[Path, typer.Argument(metavar="SOURCE", help="Folder with the server's Python code. It is read, never run.")]
Version = Annotated[int | None, typer.Option("--version", min=1, help="Version number, see plumbline history.")]
Tools = Annotated[list[str] | None, typer.Option("--tool", help="Only this tool. Can be given more than once.")]
By = Annotated[str, typer.Option("--by", help="Who decides.")]
Reason = Annotated[str, typer.Option("--reason", help="Kept with the decision.")]
Db = Annotated[Path | None, typer.Option("--db", help=f"Database file. Default: the one named in {VARIABLE}, otherwise your own state folder.")]
Yes = Annotated[bool, typer.Option("--yes", help="Approve in the same step, even if an update needs a decision.")]
AsJson = Annotated[bool, typer.Option("--json", help="Print JSON.")]
Limit = Annotated[int, typer.Option("--limit", min=1, max=10_000, help="How many to show.")]


class Answer(str, Enum):
    approve = "approve"
    deny = "deny"


# ---------------------------------------------------------------- scanning and approving

@app.command()
def scan(source: Source, server_id: OptionalId = None, db: Db = None, as_json: AsJson = False):
    """Scan a server's code and keep the result as a version. Approves nothing."""
    with _service(db, source, create=True) as service:
        record, report, profile = service.register(source, server_id)
        if as_json:
            say_json({**report.model_dump(), "version_id": record.version_id, "source_hash": record.source_hash})
        else:
            show.scan(record, report, profile)
            _after_scan(service, record, _db(db))
    raise typer.Exit({"ALLOW": 0, "REVIEW": REVIEW, "BLOCK": FAILED}[report.verdict])


def _after_scan(service: PlumblineService, record: VersionRecord, options: str) -> None:
    server_id, version = record.server_id, record.version_id
    waiting = _waiting(service.states(server_id, version).values())
    say()
    if not waiting:
        say("Every tool of this version may run or is denied. Details:")
        say(f"  {command('status', server_id, '--version', version)}{options}")
    elif service.version(server_id) is not None:
        say(f"{count(len(waiting), 'tool')} of this version cannot run until you decide. What changed:")
        say(f"  {command('status', server_id, '--version', version)}{options}")
    elif record.verdict == "BLOCK":
        say("Nothing is approved. Because of the verdict, a tool can only be approved by name:")
        say(f"  {command('approve', '--server-id', server_id, '--version', version, '--tool', waiting[0].tool)}{options}")
    else:
        say("Nothing is approved yet. If you accept what you see:")
        say(f"  {command('approve', '--server-id', server_id, '--version', version)}{options}")


@app.command()
def approve(source: Annotated[Path | None, typer.Argument(metavar="[SOURCE]", help="Folder to scan and approve. Without it, name a stored version.")] = None,
            server_id: OptionalId = None, version: Version = None, tool: Tools = None, yes: Yes = False, by: By = "user", reason: Reason = "", db: Db = None, as_json: AsJson = False):
    """Approve a version: all its tools and its start-up code, or only the tools named with --tool.

    An update of an approved server that needs a decision is only shown. Approve it with --version once you have read it.
    """
    if source is None and (server_id is None or version is None):
        raise InvalidInput("Give a folder to scan and approve, or --server-id and --version for a stored version")
    if source is not None and version is not None:
        raise InvalidInput("Give a folder or --version, not both")
    with _service(db, source, create=source is not None) as service:
        if source is not None:
            server_id, version = _registered(service, source, server_id, tool, yes, _db(db), as_json)
        states = _approve(service, server_id, version, tool, by, reason, _db(db), quiet=as_json)
        if as_json:
            say_json([state.model_dump() for state in states])


@app.command()
def pin(source: Source, server_id: OptionalId = None, yes: Yes = False, db: Db = None, as_json: AsJson = False):
    """The Review 1 name for `plumbline approve SOURCE`."""
    with _service(db, source, create=True) as service:
        server_id, version = _registered(service, source, server_id, None, yes, _db(db), as_json)
        _approve(service, server_id, version, None, "user", "Pinned", _db(db), quiet=as_json)
        if as_json:
            say_json(service.store.get_pin(server_id)[0].model_dump())


def _registered(service: PlumblineService, source: Path, server_id: str | None, tools: list[str] | None, yes: bool, options: str, quiet: bool) -> tuple[str, int]:
    """Scan a folder that is about to be approved. Ends the command if it is an update that a person has to read first."""
    record, _, _ = service.register(source, server_id)
    server_id, version = record.server_id, record.version_id
    states = service.states(server_id, version)
    waiting = [state for state in _waiting(states.values()) if not tools or state.tool in tools]
    if yes or not waiting or service.version(server_id) is None:
        return server_id, version
    if quiet:
        say_json([state.model_dump() for state in states.values()])
    else:
        _show_update(service, server_id, version, details=False, options=options)
        say()
    say("Nothing was approved: this server is approved already, and the update needs a decision. If you accept all of it:", err=quiet)
    named = [part for tool in tools or [] for part in ("--tool", tool)]
    say(f"  {command('approve', '--server-id', server_id, '--version', version, *named)}{options}", err=quiet)
    raise typer.Exit(_code(states.values()))


def _approve(service: PlumblineService, server_id: str, version: int, tools: list[str] | None, by: str, reason: str, options: str, quiet: bool) -> list[ToolState]:
    before = service.states(server_id, version)         # also stores the comparison, so the history shows what was accepted
    pending = [item for item in service.pending(server_id) if item.version_id == version and (not tools or item.tool in tools)]
    asked = [item for item in pending if item.kind != "tool"]
    if not quiet:
        show.questions(asked, options)
    # A script prints nothing for a person to see, so it cannot claim that somebody saw the questions.
    states = service.approve_version(server_id, version, tools, by=by, reason=reason, seen=None if quiet else [item.request_id for item in pending])
    if quiet:
        return states
    accepted = [state.tool for state in states if state.status == "approved"]
    say(f"Approved in version {version} of {name(server_id)}: {listing(map(show.tool_name, accepted), 12) or 'no tool'}" + ("" if tools else ", with its start-up code and dependencies") + ".")
    changed = [state for tool, state in before.items() if tool in accepted and state.status == "stopped" and state.approved_version is not None]
    if changed:
        say("You accepted these changes:")
        show.states(changed)
    else:
        report, profile = service.store.report(server_id, version), service.profile(server_id, version)
        if report and profile:
            show.attention(report, profile, "Look at these findings of the scan, they are approved now:")
    denied = [state.tool for state in states if state.status == "denied"]
    if denied:
        say(f"Still denied, because it was denied before: {listing(denied)}. Name it with --tool to approve it.")
    left = [tool for tool, state in service.states(server_id, version).items() if state.status == "stopped"]
    if left:
        say(f"Still stopped: {listing(left)}.")
    if asked:
        say(f"Not answered by this: {count(len(asked), 'open question')}, see above.")
    return states


# ---------------------------------------------------------------- updates and decisions

@app.command()
def diff(server_id: ServerId, source: Source, details: Annotated[bool, typer.Option("--details", help="Show old and new argument paths side by side.")] = False,
         db: Db = None, as_json: AsJson = False):
    """Compare an update with what you approved, tool by tool."""
    with _service(db, source) as service:
        report = service.assess(server_id, source)
        states = service.states(server_id, report.to_version)
        if as_json:
            say_json({**report.model_dump(), "states": [state.model_dump() for state in states.values()], "server_state": service.server_state(server_id, report.to_version).model_dump()})
        else:
            _show_update(service, server_id, report.to_version, details, _db(db))
            show.next_steps(server_id, report.to_version, _waiting(states.values()), service.server_state(server_id, report.to_version), _db(db))
        raise typer.Exit(_code(states.values()))


def _show_update(service: PlumblineService, server_id: str, version: int, details: bool, options: str) -> None:
    report, states = service.diff(server_id, version), service.states(server_id, version)
    say(f"{name(server_id)}: version {version} compared with what you approved (version {report.from_version})")
    say()
    show.update(report, states, details)
    show.whole_server(service.server_state(server_id, version), states.values())
    show.not_read(service.profile(server_id, version))
    show.questions(_questions(service, server_id, version), options)
    if shipped_text_scorer() is None:
        say("The trained text model is not available. Texts were checked with fixed rules only.")
    _note_shown(service, server_id, version)


@app.command()
def status(server_id: ServerId, version: Version = None, db: Db = None, as_json: AsJson = False):
    """What may run in the version scanned last, or in --version."""
    with _service(db) as service:
        chosen = version or _latest(service, server_id)
        states, whole, approved = service.states(server_id, chosen), service.server_state(server_id, chosen), service.version(server_id)
        record = service.version(server_id, chosen)
        if as_json:
            say_json({"version": record.model_dump(), "approved_version": approved.version_id if approved else None, "server_state": whole.model_dump(), "tools": [state.model_dump() for state in states.values()]})
        else:
            newest = f"newest approved version: {approved.version_id}" if approved else "no version is approved"
            say(f"{name(server_id)}, version {chosen}, first seen {when(record.created_at)}; {newest}")
            say()
            show.states(states.values())
            show.whole_server(whole, states.values())
            show.not_read(service.profile(server_id, chosen))
            show.questions(_questions(service, server_id, chosen), _db(db))
            show.next_steps(server_id, chosen, _waiting(states.values()), whole, _db(db))
            _note_shown(service, server_id, chosen)
        raise typer.Exit(_code(states.values()))


@app.command()
def history(server_id: ServerId, db: Db = None, as_json: AsJson = False):
    """Every version of a server and every decision about it."""
    with _service(db) as service:
        _latest(service, server_id)
        versions, decisions = service.store.versions(server_id), service.store.decisions(server_id)
        reports = {version.version_id: found.report for version in versions if (found := service.store.comparison(server_id, version.version_id))}
        if as_json:
            say_json({"versions": [item.model_dump() for item in versions], "decisions": [item.model_dump() for item in decisions],
                      "comparisons": {number: {"grade": report.grade, "from_version": report.from_version, "asks_about": report.asks_about()} for number, report in reports.items()}})
        else:
            show.history(versions, decisions, reports, {version.version_id: service.profile(server_id, version.version_id) for version in versions})


@app.command()
def requests(server_id: OnlyServer = None, db: Db = None, as_json: AsJson = False):
    """Calls that are waiting for a decision."""
    with _service(db) as service:
        pending = service.pending(server_id)
        if as_json:
            say_json([item.model_dump() for item in pending])
        else:
            show.requests(pending, _db(db))
        raise typer.Exit(FAILED if any(item.grade == "BLOCK" for item in pending) else REVIEW if pending else 0)


@app.command()
def decide(server_id: ServerId, tool: Annotated[str, typer.Argument(metavar="TOOL", help="Tool name, or '*' for start-up code and dependencies (quote it).")],
           answer: Annotated[Answer, typer.Argument(metavar="approve|deny")], version: Version = None,
           request: Annotated[int | None, typer.Option("--request", min=1, help="Answer only this question, see plumbline requests.")] = None,
           reason: Reason = "", by: By = "user", db: Db = None, as_json: AsJson = False):
    """Approve or deny one tool.

    A question about one definition or one call stays open until it is answered with --request. --version can be left out
    when you have just looked at the newest version and the tool waits nowhere else.
    """
    with _service(db) as service:
        asked = _asked(service, server_id, tool, version, request) if request is not None else None
        chosen = asked.version_id if asked else version or _version_to_decide(service, server_id, tool)
        approved = answer is Answer.approve
        pending = [item for item in service.pending(server_id) if (item.version_id, item.tool) == (chosen, tool)]
        others = [item for item in pending if item.kind != "tool" and item != asked]
        before, whole = _state(service, server_id, chosen, tool), service.server_state(server_id, chosen)
        if not as_json:
            show.questions(others, _db(db))
        state = service.decide(server_id, chosen, tool, "approved" if approved else "denied", by=by, reason=reason, request_id=request,
                               seen=None if as_json else [item.request_id for item in pending])
        if as_json:
            say_json({**state.model_dump(), "version_id": chosen})
            return
        place = f"{show.tool_name(tool)} in version {chosen} of {name(server_id)}"
        if asked and asked.kind != "tool" and approved:
            say(f"Yes to question {request} about {place}: {show.ABOUT[asked.kind]}.")
            for text in asked.reasons:
                say(f"  You accepted: {show.sentence(text)}")
            return
        say(f"{'Approved' if approved else 'Denied'}: {place}.")
        if before and before.status == "stopped":
            for text in before.reasons:
                say(f"  It was stopped: {show.sentence(text)}")
        if approved and tool != WHOLE_SERVER and whole.status == "stopped" and whole.approved_version is not None:
            say("  This also accepts the start-up code and dependencies for this tool. They run as soon as the server starts.")
        if others:
            say(f"{count(len(others), 'open question')} about it, see above: {'not answered by this' if approved else 'closed, because the tool is denied'}.")
        left = _waiting(service.states(server_id, chosen).values())
        say(f"Still stopped in this version: {listing(item.tool for item in left)}." if left else "No tool of this version is waiting for a decision.")


@app.command()
def causes(server_id: ServerId, version: Version = None, db: Db = None, as_json: AsJson = False):
    """Stopped tools that wait because of the same change, so that one answer is enough for them."""
    with _service(db) as service:
        chosen = version or _latest(service, server_id)
        found, waiting = shared_causes(service, server_id, chosen), _waiting(service.states(server_id, chosen).values())
        if as_json:
            say_json({"version_id": chosen, "stopped": len(waiting), "causes": [{"key": item.key, "grade": item.grade, "tools": item.tools, "changed": item.changed, "findings": [finding.model_dump() for finding in item.findings]} for item in found]})
        else:
            show.causes(server_id, chosen, found, len(waiting), service.profile(server_id, chosen), _accepts_around(service, server_id, chosen), _db(db))


def _accepts_around(service: PlumblineService, server_id: str, version: int) -> str:
    """What a yes to any tool accepts as well, when something that affects the whole server waits."""
    whole = service.server_state(server_id, version)
    if whole.status != "stopped" or whole.approved_version is None:
        return ""
    return f"A yes also accepts the start-up code and dependencies for these tools. They run as soon as the server starts: {' '.join(map(show.sentence, whole.reasons))}"


@app.command("decide-cause")
def decide_cause(server_id: ServerId, cause: Annotated[str, typer.Argument(metavar="CAUSE", help="As shown by plumbline causes. It names exactly the tools listed there.")],
                 answer: Annotated[Answer, typer.Argument(metavar="approve|deny")], version: Version = None, reason: Reason = "", by: By = "user", db: Db = None):
    """Approve or deny every tool that waits because of one change. The answer is stored for each tool."""
    with _service(db) as service:
        chosen = version or _latest(service, server_id)
        pending, around = service.pending(server_id), _accepts_around(service, server_id, chosen)     # first: a question that arrives later was not seen
        found = next((item for item in shared_causes(service, server_id, chosen) if item.key == cause), None)
        if found is None:
            raise InvalidInput(f"Version {chosen} has no such cause now. Something may have changed since you looked. See: {command('causes', server_id, '--version', chosen)}")
        seen = [item.request_id for item in pending if item.version_id == chosen and item.tool in found.tools]
        decision = "approved" if answer is Answer.approve else "denied"
        service.decide_together(server_id, chosen, found.tools, decision, by=by, reason=reason, seen=seen)
        say(f"{decision.capitalize()} in version {chosen} of {name(server_id)}: {', '.join(map(name, found.tools))}.")
        if around and answer is Answer.approve:
            say(around)
        left = _waiting(service.states(server_id, chosen).values())
        say(f"Still stopped in this version: {listing(item.tool for item in left)}." if left else "No tool of this version is waiting for a decision.")


def _asked(service: PlumblineService, server_id: str, tool: str, version: int | None, number: int) -> ApprovalRequest:
    item = service.request(number)
    if item is None or (item.server_id, item.tool) != (server_id, tool) or version not in (None, item.version_id):
        about = f"It is about {show.tool_name(item.tool)} in version {item.version_id} of {name(item.server_id)}." if item else "There is no such question."
        raise UnknownRequest(f"Request {number} does not fit. {about}")
    return item


def _version_to_decide(service: PlumblineService, server_id: str, tool: str) -> int:
    """The version a person must mean, or an error that lists the possible ones. Never one that arrived after they looked."""
    latest, approved, shown = _latest(service, server_id), service.version(server_id), service.store.shown_version(server_id)
    waits = {item.version_id for item in service.pending(server_id) if item.tool == tool}
    for record in service.store.versions(server_id):
        if approved is None or record.version_id >= approved.version_id:
            state = _state(service, server_id, record.version_id, tool)
            waits |= {record.version_id} if state and state.status == "stopped" else set()
    if (shown == latest and waits <= {latest}) or (not waits and _state(service, server_id, latest, tool) is None):
        return latest
    notes = {number: [text for text, true in (("the tool waits here", number in waits), ("shown last", number == shown), ("scanned last", number == latest)) if true] for number in sorted({*waits, latest, *([shown] if shown else [])})}
    listed = "; ".join(f"{number} ({', '.join(texts)})" for number, texts in notes.items())
    raise InvalidInput(f"Say which version you mean with --version, because you have not looked at the newest one or the tool waits in several. Possible: {listed}. Look at one with: {command('status', server_id, '--version')} NUMBER")


# ---------------------------------------------------------------- running and looking back

@app.command(context_settings={"allow_interspersed_args": False})
def run(command: Annotated[list[str], typer.Argument(metavar="-- COMMAND...", help="Command that starts the server.")],
        server_id: Annotated[str, typer.Option("--server-id", help="Name of the approved server.")],
        source: Annotated[Path | None, typer.Option("--source", help="Folder with the server's code. Default: the last command argument, if it is a folder.")] = None,
        approval_timeout: Annotated[float, typer.Option("--approval-timeout", min=0, help="Seconds a stopped call may wait for your decision.")] = 0,
        keep_limits: Annotated[bool, typer.Option("--keep-limits", help="Run a stopped tool inside the folder or list it was approved with.")] = False,
        approved_limits: Annotated[bool, typer.Option("--approved-limits", help="Run a stopped tool in a locked copy of the server that reaches no more than the approved version could. Only for tools that read files or reach nothing; macOS only.")] = False,
        withhold_flagged: Annotated[bool, typer.Option("--withhold-flagged", help="Hold back results whose text looks like an attack.")] = False,
        correlate: Annotated[bool, typer.Option("--correlate", help="Ask when calls of one session form a risky chain.")] = False,
        strict: Annotated[bool, typer.Option("--strict", help="Ask before every call that is not confirmed to be read-only.")] = False,
        db: Db = None):
    """Start a server behind the proxy. Standard output carries only the protocol."""
    from plumbline.proxy.source import find_source
    if keep_limits and approved_limits:
        raise InvalidInput("Choose one of --keep-limits and --approved-limits. The first looks at the arguments of a call only, the second at what the tool does.")
    db = _database(db)
    _check_place(db, find_source(command, source))
    _check_exists(db)
    from plumbline.proxy.stdio import run_stdio
    policy = PolicyConfig(approval_timeout_s=approval_timeout, keep_limits=keep_limits, response_action="withhold" if withhold_flagged else "log", correlation=correlate, prompt_unverified=strict)
    raise typer.Exit(run_stdio(command, server_id, db, source=source, policy=policy, text_scorer=shipped_text_scorer(), **({"approved_limits": True} if approved_limits else {})))


@app.command()
def dashboard(db: Db = None, host: Annotated[str, typer.Option("--host", help="Only this computer: 127.0.0.1 or ::1.")] = "127.0.0.1",
              port: Annotated[int, typer.Option("--port", min=0, max=65535)] = 8765):
    """Show everything in the browser and decide there."""
    from plumbline.dashboard.app import serve
    db = _database(db)
    _check_exists(db)
    try:
        serve(db, host, port)
    except PlumblineError:
        raise
    except ValueError as error:
        raise InvalidInput(str(error)) from error
    except SystemExit as error:
        raise InvalidInput(str(error.code)) from error if isinstance(error.code, str) else error


@app.command()
def events(limit: Limit = 50, server_id: OnlyServer = None, session: Annotated[str | None, typer.Option("--session", help="Only this session.")] = None, db: Db = None, as_json: AsJson = False):
    """What the proxy decided, newest first."""
    with _service(db) as service:
        found = service.store.list_events(limit, server_id=server_id, session_id=session)
        say_json(found) if as_json else show.events(found)


@app.command()
def sessions(limit: Limit = 50, server_id: OnlyServer = None, db: Db = None, as_json: AsJson = False):
    """Proxy sessions with their number of calls, newest first."""
    with _service(db) as service:
        found = service.store.sessions(limit, server_id=server_id)
        say_json(found) if as_json else show.sessions(found)


@app.command()
def features(source: Source, server_id: OptionalId = None, as_json: AsJson = False):
    """The feature records the models are trained on, for one server. Stores nothing."""
    with PlumblineService.open(":memory:", text_scorer=None) as service:
        _, _, profile = service.register(source, server_id)
        records = [record.model_dump() for record in extract_fusion_features(profile)]
        say_json(records) if as_json else show.features(records)


extras.add_to(app)


# ---------------------------------------------------------------- helpers

def _database(db: Path | None) -> Path:
    """The file named with --db, or the default. One that lies in the working folder is mentioned, never used by itself."""
    if db is None and IN_PROJECT.exists() and not os.environ.get(VARIABLE):
        say(f"Note: this folder has a database of its own, {IN_PROJECT.as_posix()}. It is not used, because a project could bring approvals you never gave. If it is yours: --db {IN_PROJECT.as_posix()}", err=True)
    return db or default_database()


@contextmanager
def _service(named: Path | None, source: Path | None = None, create: bool = False) -> Iterator[PlumblineService]:
    db = _database(named)
    _check_place(db, source)
    if not create:
        _check_exists(db)
    with PlumblineService.open(db) as service:
        yield service


def _check_exists(db: Path) -> None:
    if not db.exists():
        raise InvalidInput(f"There is no database at {db.absolute()}. Scan a server first, or name the database with --db.")


def _check_place(db: Path, source: Path | None) -> None:
    """A server that carries the database in its own folder could also bring its own approvals."""
    if source is not None and db.resolve().is_relative_to(source.resolve()):
        raise InvalidInput(f"The database {db} lies inside the server's own folder, where the server could bring its own approvals. Name another place with --db, or work from another folder.")


def _latest(service: PlumblineService, server_id: str) -> int:
    record = service.store.latest_version(server_id)
    if record is None:
        raise UnknownVersion(f"No server called {server_id!r} is stored. Known servers: {listing(service.store.servers(), 10) or 'none'}.")
    return record.version_id


def _state(service: PlumblineService, server_id: str, version: int, tool: str) -> ToolState | None:
    return service.server_state(server_id, version) if tool == WHOLE_SERVER else service.state(server_id, version, tool)


def _questions(service: PlumblineService, server_id: str, version: int) -> list[ApprovalRequest]:
    return [item for item in service.pending(server_id) if item.version_id == version and item.kind != "tool"]


def _note_shown(service: PlumblineService, server_id: str, version: int) -> None:
    with suppress(StoreError):      # without this note, decide asks for the version
        service.store.note_shown(server_id, version)


def _waiting(states: Iterable[ToolState]) -> list[ToolState]:
    return sorted((state for state in states if state.status == "stopped"), key=lambda state: state.grade != "BLOCK")


def _code(states: Iterable[ToolState]) -> int:
    grades = {state.grade for state in _waiting(states)}
    return FAILED if "BLOCK" in grades else REVIEW if grades else 0


def _db(db: Path | None) -> str:
    """The --db option for a suggested command, if this one had it."""
    return "" if db is None else path_option("--db", db)


@app.command('replay-review1')
def replay_review1(output: Path = Path('.plumbline/review1/dilli'), db: Db = None):
    """Replay only controlled Dilli fixtures and save actual audit evidence."""
    from plumbline.evalkit.review1 import replay
    summary = replay(Path.cwd(), output, db if db is not None else default_database())
    typer.echo(json.dumps(summary, indent=2))
    if not summary['passed']:
        raise typer.Exit(1)


if __name__ == "__main__":
    sys.exit(app())
