"""Runs tasks immediately or after a delay and remembers what happened."""
import asyncio
import itertools
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from importlib import import_module
from operator import attrgetter

from jobtasks import TASKS


@dataclass
class Job:
    number: int
    task: str
    argument: str
    due: str
    state: str = "waiting"
    result: str = ""


class Scheduler:
    def __init__(self) -> None:
        self._numbers = itertools.count(1)
        self._jobs: dict[int, Job] = {}
        self._timers: dict[int, asyncio.TimerHandle] = {}

    def find(self, task: str) -> Callable[[str], object]:
        """Return the function that belongs to a task."""
        if task in TASKS:
            return TASKS[task]
        module, _, name = task.partition(":")
        return attrgetter(name)(import_module(module))

    async def run_now(self, task: str, argument: str) -> dict:
        function = self.find(task)
        job = self._add(task, argument, 0)
        await self._execute(job, function)
        return asdict(job)

    def run_later(self, task: str, argument: str, minutes: float) -> dict:
        function = self.find(task)
        job = self._add(task, argument, minutes)
        loop = asyncio.get_running_loop()
        self._timers[job.number] = loop.call_later(
            minutes * 60, lambda: loop.create_task(self._execute(job, function))
        )
        return asdict(job)

    def cancel(self, number: int) -> dict:
        job = self._jobs.get(number)
        if job is None or job.state != "waiting":
            raise ValueError(f"job {number} is not waiting")
        self._timers.pop(number).cancel()
        job.state = "cancelled"
        return asdict(job)

    def jobs(self) -> list[dict]:
        return [asdict(job) for job in self._jobs.values()]

    def _add(self, task: str, argument: str, minutes: float) -> Job:
        due = datetime.now() + timedelta(minutes=minutes)
        job = Job(next(self._numbers), task, argument, due.isoformat(timespec="seconds"))
        self._jobs[job.number] = job
        return job

    async def _execute(self, job: Job, function: Callable[[str], object]) -> None:
        self._timers.pop(job.number, None)
        job.state = "running"
        try:
            job.result = str(await asyncio.to_thread(function, job.argument))
            job.state = "done"
        except Exception as exc:
            job.result = f"{type(exc).__name__}: {exc}"
            job.state = "failed"
