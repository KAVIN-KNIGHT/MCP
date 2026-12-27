"""Tools for looking at and handling alerts."""

from __future__ import annotations

from typing import Annotated, Any

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from pydantic import Field

from pager import PagerClient

AlertId = Annotated[int, Field(description="Number of the alert")]
ServiceName = Annotated[str | None, Field(description="Service name, your home service when left out")]


def one_line(alert: dict[str, Any]) -> str:
    return f"#{alert['id']} [{alert['severity']}] {alert['service']}: {alert['summary']}"


def register_alert_tools(mcp: FastMCP, pager: PagerClient) -> None:
    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
    async def open_alerts(service: ServiceName = None) -> list[str]:
        """List the open alerts of a service."""
        return [one_line(alert) for alert in await pager.open_alerts(service)]

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
    async def alert_details(alert_id: AlertId) -> dict[str, Any]:
        """Show everything known about one alert."""
        return await pager.alert(alert_id)

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, idempotentHint=True))
    async def acknowledge_alerts(
        service: ServiceName = None,
        note: Annotated[str, Field(description="Note for the timeline")] = "",
    ) -> str:
        """Acknowledge the open alerts of a service."""
        numbers = []
        for alert in await pager.open_alerts(service):
            await pager.acknowledge(alert["id"], note)
            numbers.append(f"#{alert['id']}")
        return f"Acknowledged {', '.join(numbers)}" if numbers else "Nothing to acknowledge."

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=False))
    async def silence_alert(
        alert_id: AlertId,
        minutes: Annotated[int, Field(description="Length of the silence", ge=5, le=480)] = 60,
    ) -> str:
        """Silence a single alert for a while."""
        result = await pager.silence(alert_id, minutes)
        return f"Alert #{alert_id} is silent until {result['until']}"

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
    async def on_call_now(service: ServiceName = None) -> str:
        """Tell who is on call for a service."""
        shift = await pager.on_call(service)
        return f"{shift['person']} is on call for {shift['service']} until {shift['until']}"
