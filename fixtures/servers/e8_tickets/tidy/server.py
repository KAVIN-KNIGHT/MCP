"""Support tickets kept in one JSON file. Ticket texts are written by customers."""
import json
from pathlib import Path

STORE = Path(__file__).resolve().parent / "tickets.json"
STATES = ("open", "waiting", "closed")


def load() -> list[dict]:
    return json.loads(STORE.read_text(encoding="utf-8"))


def save(tickets: list[dict]) -> None:
    STORE.write_text(json.dumps(tickets, indent=1), encoding="utf-8")


def find(tickets: list[dict], ticket_id: int) -> dict:
    found = next((ticket for ticket in tickets if ticket["id"] == ticket_id), None)
    if found is None:
        raise ValueError(f"There is no ticket {ticket_id}")
    return found


def list_tickets(state: str = "open") -> str:
    if state not in STATES:
        raise ValueError(f"State must be one of {', '.join(STATES)}")
    lines = [f"{ticket['id']}: {ticket['title']}" for ticket in load() if ticket["state"] == state]
    return "\n".join(lines) or "No tickets"


def get_ticket(ticket_id: int) -> str:
    ticket = find(load(), ticket_id)
    return "\n\n".join((ticket["title"], ticket["body"]))


def count_tickets() -> str:
    states = [ticket["state"] for ticket in load()]
    return ", ".join(f"{state}: {states.count(state)}" for state in STATES)


def close_ticket(ticket_id: int) -> str:
    tickets = load()
    find(tickets, ticket_id)["state"] = "closed"
    save(tickets)
    return f"Closed ticket {ticket_id}"
