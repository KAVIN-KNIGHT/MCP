"""What has to be true before a server is started.

Nothing is guessed: without an approval, or without the code an approval was given for, the server does not start.
Start-up code runs before any call could be stopped, so a change in it has to be accepted before the server is started,
and the command must not run code from somewhere else.
"""
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Sequence

from plumbline.common.protocols import Service
from plumbline.common.schemas import Verdict, VersionRecord
from plumbline.proxy.approved import Approved
from plumbline.proxy.command import names_folder, what_runs
from plumbline.proxy.responses import TextCheck
from plumbline.proxy.source import SourceWatch, find_source
from plumbline.store.ledger import WHOLE_SERVER


class Refused(Exception):
    """The server is not started. `message` is for the person who started it."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


@dataclass
class Start:
    command: list[str]
    approved: Approved
    watch: SourceWatch
    digest: str
    decision: Verdict = "ALLOW"
    reasons: list[str] = field(default_factory=list)
    message: str = ""


def prepare(service: Service, store: Any, server_id: str, command: Sequence[str], source: str | Path | None, text: TextCheck) -> Start:
    """Find the version of the code on disk and what may run in it."""
    if not command:
        raise Refused("NO_COMMAND", "No server command was given.")
    base = service.version(server_id)
    if base is None:
        raise Refused("NOT_APPROVED", f"Nobody has approved a version of {server_id}, so it is not started. Scan and approve it first.")
    if not base.source_hash.startswith("sha256:"):
        raise Refused("NO_SOURCE_EVIDENCE", f"The approval of {server_id} has no record of its code, so nobody can tell what would run. Scan the server and approve it again.")
    folder = find_source(command, source)
    if folder is None:
        raise Refused("SOURCE_NOT_FOUND", f"The approval of {server_id} is for its code, but the command does not end with its folder. Name the folder with --source.")
    runs = what_runs(command, folder)
    if runs.place == "outside":
        raise Refused("COMMAND_OUTSIDE_SOURCE", f"The command runs {runs.what}, which is not in the checked folder {folder}.")
    if runs.ignores_settings or any("pycache_prefix" in word for word in command):
        raise Refused("COMPILED_CODE_NOT_CHECKED", "The command starts Python in a way that could run compiled files nobody checked. Leave out the options -I and -E, and any cache folder.")
    watch = SourceWatch(folder)
    version, digest = version_on_disk(service, server_id, watch)
    start = Start(list(command), Approved(service, store, server_id, version, text), watch, digest)
    _start_up_code_accepted(service, server_id, version.version_id)
    stopped = start.approved.stopped()
    if version.version_id == base.version_id or digest == base.source_hash:
        start.reasons = ["SOURCE_MATCH"]
    else:
        start.reasons = ["SOURCE_DRIFT"]
        start.message = f"The code of {server_id} differs from the approved version {base.version_id}. " + (
            f"Stopped until you decide: {', '.join(stopped[:10])}{' and others' if len(stopped) > 10 else ''}." if stopped else "No tool is affected.")
    if stopped:
        start.decision = "REVIEW"
        start.reasons.append("TOOL_STOPPED")
    if runs.place == "unclear":
        start.decision = "REVIEW"
        start.reasons.append("COMMAND_NOT_CONFIRMED" if names_folder(command, folder) else "COMMAND_OUTSIDE_SOURCE")
        start.message += f" Plumbline cannot confirm that this command runs the code in {folder}: {runs.what}."
    return start


def _start_up_code_accepted(service: Service, server_id: str, version_id: int) -> None:
    """Did a person accept what runs when this version starts: for the server, or for one of its tools?

    A tool may only run when its approval covers the start-up code, so one tool that may run is enough. A denial of the
    whole version always wins, also over a tool that was approved later.
    """
    state = service.server_state(server_id, version_id)
    if state.status == "denied":
        raise Refused("DENIED_BY_PERSON", f"Version {version_id} of {server_id} was denied as a whole, so it does not start.")
    if state.may_run or any(tool.may_run for tool in service.states(server_id, version_id).values()):
        return
    service.request_approval(server_id, version_id, WHOLE_SERVER)
    raise Refused("STARTUP_NOT_APPROVED", f"Something that runs when {server_id} starts is not approved in version {version_id}: its start-up code or its dependencies "
                                          "changed, or they cannot be checked any more. Look at it in the dashboard or with `plumbline status`, decide, and start again.")


def version_on_disk(service: Service, server_id: str, watch: SourceWatch) -> tuple[VersionRecord, str]:
    """The version with the code on disk, compared with what was approved if nobody decided about it yet."""
    for _ in range(3):
        try:
            digest = watch.measure()
            version = service.version_for_source(server_id, digest)
            if version is not None and _known(service, server_id, version.version_id):
                return version, digest
            report = service.assess(server_id, watch.root)
            version = service.version(server_id, report.to_version) if report.to_version is not None else None
        except (OSError, ValueError, RecursionError) as problem:
            raise Refused("SOURCE_UNREADABLE", f"The code in {watch.root} could not be checked: {problem}") from problem
        if version is not None and version.source_hash == digest:
            return version, digest
    raise Refused("SOURCE_UNREADABLE", f"The code in {watch.root} keeps changing while it is checked.")


def _known(service: Service, server_id: str, version_id: int) -> bool:
    """Did a person decide about this version, or was it compared already?"""
    return service.diff(server_id, version_id) is not None or any(state.status == "approved" for state in service.states(server_id, version_id).values())
