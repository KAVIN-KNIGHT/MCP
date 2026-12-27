"""Which decisions count. The store only appends decisions; these rules say what they add up to."""
from collections.abc import Iterable

from plumbline.common.schemas import ToolApproval

# Pseudo-tool for start-up code and dependencies. They run before any tool and can affect all of them.
WHOLE_SERVER = "*"


class Ledger:
    """The decisions of one server, oldest first. The last decision about a tool in a version is the one that counts."""

    def __init__(self, decisions: Iterable[ToolApproval]):
        self._last: dict[str, dict[int, tuple[int, ToolApproval]]] = {}
        for order, item in enumerate(decisions):
            self._last.setdefault(item.tool, {})[item.version_id] = (order, item)

    def decision(self, tool: str, version_id: int) -> ToolApproval | None:
        """The decision that applies to a tool in this version.

        Denying the whole server covers every tool, also one approved later: its start-up code runs before any tool, so the
        version does not start. That holds until the whole server itself is approved.
        """
        _, own = self._last.get(tool, {}).get(version_id, (-1, None))
        _, whole = self._last.get(WHOLE_SERVER, {}).get(version_id, (-1, None))
        return whole if whole and whole.decision == "denied" else own

    def approvals(self, tool: str) -> dict[int, int]:
        """Versions in which the approval of this tool still stands, each with its place in the order of decisions."""
        return {
            version_id: order for version_id, (order, _) in self._last.get(tool, {}).items()
            if (applies := self.decision(tool, version_id)) and applies.decision == "approved"
        }

    def tools(self) -> list[str]:
        """Every tool somebody decided about, in any version."""
        return [tool for tool in self._last if tool != WHOLE_SERVER]

    def newest_approved(self) -> int | None:
        """The highest version in which an approval still stands."""
        return max((version_id for tool in self._last for version_id in self.approvals(tool)), default=None)
