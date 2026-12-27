"""Which open requests a decision answers. One rule for every store, applied inside the transaction that writes."""
from collections.abc import Collection, Iterable, Sequence
from typing import Literal, NamedTuple

from plumbline.common.schemas import ApprovalRequest, RequestKind
from plumbline.store.errors import AlreadyDecided, InvalidInput, PlumblineError, QuestionArrived, UnknownRequest

SUBJECT_LENGTH = 200


class Open(NamedTuple):
    """A pending request about the version that is decided on."""
    request_id: int
    tool: str
    kind: RequestKind       # "tool" asks whether it may run at all; the others ask about one definition or one call


def answered(pending: Iterable[Open], tools: Sequence[str], decision: Literal["approved", "denied"], request_id: int | None, seen: Collection[int] | None) -> tuple[list[int], bool]:
    """The requests to close, and whether the decision counts for the tools as a whole.

    Raises QuestionArrived if something is open about these tools that the person had not seen.
    """
    about = [item for item in pending if item.tool in tools]
    unseen = [item.request_id for item in about if seen is not None and item.request_id not in seen and item.request_id != request_id]
    if unseen:
        raise QuestionArrived(unseen)
    if decision == "denied":
        return [item.request_id for item in about], True
    if any(item.request_id == request_id and item.kind != "tool" for item in about):
        return [request_id], False          # yes to one definition or one call is not a yes to the tool
    return [item.request_id for item in about if item.kind == "tool"], True


def wrong_request(request_id: int, found: ApprovalRequest | None) -> PlumblineError:
    """Why this request cannot be answered by this decision."""
    if found is None:
        return UnknownRequest(f"There is no request {request_id}")
    if found.status != "pending":
        return AlreadyDecided.by_someone(request_id, found.status, found.decided_by, found.decided_at)
    return UnknownRequest(f"Request {request_id} is about {found.tool!r} in version {found.version_id} of {found.server_id}. Nothing was changed.")


def check_subject(subject: object) -> None:
    if not isinstance(subject, str) or len(subject) > SUBJECT_LENGTH or not subject.isprintable():
        raise InvalidInput(f"The subject of a request is at most {SUBJECT_LENGTH} printable characters")
