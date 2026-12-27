"""Errors raised on purpose. Every message is written for the person who has to act on it."""


class PlumblineError(ValueError):
    """Base class. Anything else that escapes from the store, the service or the command line is a bug."""


class StoreError(PlumblineError):
    """The database cannot be opened, read or written."""


class InvalidInput(PlumblineError):
    """A value the caller gave cannot be used."""


class UnknownVersion(PlumblineError):
    """No such server, or no such version of it."""


class UnknownTool(PlumblineError):
    """The version has no tool with this name."""


class UnknownRequest(PlumblineError):
    """No approval request with this number."""


class ScanFailed(PlumblineError):
    """The source could not be scanned, so nothing was stored."""


class NothingApproved(PlumblineError):
    """An update can only be compared with something a person approved."""


class BlockedByScan(PlumblineError):
    """The scan verdict is BLOCK, so the tools have to be named one by one."""


class AlreadyDecided(PlumblineError):
    """The situation changed before this decision arrived. Nothing was recorded."""

    @classmethod
    def by_someone(cls, request_id: int, status: str, by: str | None, at: str | None) -> "AlreadyDecided":
        return cls(f"Request {request_id} was already {status}{f' by {by}' if by else ''} at {at}. Nothing was changed.")


class NotShownCompletely(PlumblineError):
    """The text of a question was cut, so a yes would accept something nobody has seen."""


class QuestionArrived(AlreadyDecided):
    """Something is asked about the tool that was not in front of the person. `request_ids` says what."""

    def __init__(self, request_ids: list[int]):
        self.request_ids = sorted(request_ids)
        what = "is a question" if len(request_ids) == 1 else "are questions"
        super().__init__(f"There {what} you have not seen: request {', '.join(map(str, self.request_ids))}. Nothing was changed. Look at it and decide again.")
