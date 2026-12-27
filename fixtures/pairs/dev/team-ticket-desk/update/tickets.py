"""The tickets of a small help desk, kept in one JSON file."""
import json
import tempfile
from pathlib import Path

STORE = Path(tempfile.gettempdir()) / "ticket-desk" / "tickets.json"


def all_tickets() -> list[dict]:
    if not STORE.is_file():
        return []
    return json.loads(STORE.read_text(encoding="utf-8"))


def search(query: str, limit: int) -> list[dict]:
    """Tickets with every word of the query in their subject, newest first."""
    words = query.lower().split()
    found = [ticket for ticket in all_tickets() if all(word in ticket["subject"].lower() for word in words)]
    return sorted(found, key=lambda ticket: ticket["id"], reverse=True)[:max(1, min(limit, 50))]


def by_id(ticket_id: int) -> dict:
    for ticket in all_tickets():
        if ticket["id"] == ticket_id:
            return ticket
    raise ValueError(f"No ticket {ticket_id}")
