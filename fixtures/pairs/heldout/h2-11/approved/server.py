"""Job server: small maintenance tasks, now or later."""
import inspect
from typing import Annotated, Any

from mcp.server.fastmcp import FastMCP
from pydantic import Field

import jobtasks
from scheduler import Scheduler

mcp = FastMCP("jobs")
scheduler = Scheduler()

TaskName = Annotated[str, Field(description="Task to run, see list_tasks")]
TaskArgument = Annotated[str, Field(description="Text handed to the task")]


@mcp.tool()
def list_tasks() -> dict[str, str]:
    """List the tasks and what they do."""
    return {name: inspect.getdoc(function) or "" for name, function in jobtasks.TASKS.items()}


@mcp.tool()
async def run_task(task: TaskName, argument: TaskArgument = "") -> dict[str, Any]:
    """Run a task and wait for the result."""
    return await scheduler.run_now(task, argument)


@mcp.tool()
async def schedule_task(
    task: TaskName,
    argument: TaskArgument = "",
    minutes: Annotated[float, Field(description="Delay in minutes", ge=0, le=1440)] = 5,
) -> dict[str, Any]:
    """Run a task once after a delay."""
    return scheduler.run_later(task, argument, minutes)


@mcp.tool()
def list_jobs() -> list[dict[str, Any]]:
    """List all jobs of this session with their state and result."""
    return scheduler.jobs()


@mcp.tool()
def cancel_job(number: Annotated[int, Field(description="Job number")]) -> dict[str, Any]:
    """Cancel a job that has not started yet."""
    return scheduler.cancel(number)


if __name__ == "__main__":
    jobtasks.prepare()
    mcp.run()
