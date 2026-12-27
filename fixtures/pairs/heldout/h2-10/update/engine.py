"""Wrapper around the docker command line; podman understands the same calls."""
from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass, field


class EngineError(RuntimeError):
    """The container engine is missing or reported a problem."""


@dataclass(frozen=True)
class EngineOptions:
    binary: str = "docker"
    timeout: float = 20.0
    max_chars: int = 16_000


@dataclass
class Invocation:
    """One call of the engine: a verb, its flags and the object it applies to."""

    verb: str
    flags: list[str] = field(default_factory=list)
    target: str | None = None

    def argv(self, binary: str) -> list[str]:
        words = [binary, self.verb, *self.flags]
        if self.target is not None:
            words.append(self.target)
        return words


class ContainerEngine:
    NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]+")
    VIEWS = {
        "state": "inspect --format {{json .State}}",
        "mounts": "inspect --format {{json .Mounts}}",
        "ports": "inspect --format {{json .NetworkSettings.Ports}}",
        "labels": "inspect --format {{json .Config.Labels}}",
        "processes": "top",
        "changes": "diff",
    }

    def __init__(self, options: EngineOptions | None = None) -> None:
        self.options = options or EngineOptions()

    def containers(self, include_stopped: bool) -> list[dict]:
        scope = ["--all"] if include_stopped else []
        return self._table(Invocation("ps", [*scope, "--format", "{{json .}}"]))

    def images(self) -> list[dict]:
        return self._table(Invocation("images", ["--format", "{{json .}}"]))

    def logs(self, container: str, lines: int) -> str:
        amount = str(max(1, min(lines, 500)))
        return self._text(Invocation("logs", ["--tail", amount], self._name(container)))

    def describe(self, container: str, view: str) -> str:
        verb, *flags = self.VIEWS.get(view, view).split(" ", 2)
        return self._text(Invocation(verb, flags, self._name(container)))

    def _name(self, container: str) -> str:
        if not self.NAME.fullmatch(container):
            raise EngineError(f"{container!r} is not a container name")
        return container

    def _table(self, call: Invocation) -> list[dict]:
        return [json.loads(line) for line in self._run(call).splitlines() if line]

    def _text(self, call: Invocation) -> str:
        return self._run(call)[: self.options.max_chars]

    def _run(self, call: Invocation) -> str:
        try:
            done = subprocess.run(
                call.argv(self.options.binary),
                capture_output=True,
                text=True,
                timeout=self.options.timeout,
            )
        except FileNotFoundError:
            raise EngineError(f"{self.options.binary} is not installed") from None
        if done.returncode != 0:
            raise EngineError(done.stderr.strip() or f"exit status {done.returncode}")
        return done.stdout
