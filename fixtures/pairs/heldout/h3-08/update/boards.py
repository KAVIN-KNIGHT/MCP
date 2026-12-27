"""Client for the Kanda project boards API."""

import os
from collections import Counter
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

import requests


class BoardError(Exception):
    """The boards API refused a request."""


class BoardClient:
    base_url = "https://boards.example.invalid/api"

    def __init__(self, token=None):
        self.session = requests.Session()
        self.session.headers["Authorization"] = "Bearer " + (token or os.environ.get("KANDA_TOKEN", ""))

    def _request(self, method, *segments, **kwargs):
        path = "/".join(quote(str(segment), safe="") for segment in segments)
        resp = self.session.request(method, f"{self.base_url}/{path}", timeout=15, **kwargs)
        if resp.status_code >= 400:
            raise BoardError(f"{method} /{path} returned {resp.status_code}")
        return resp.json() if resp.content else {}

    def projects(self):
        return self._request("GET", "projects")

    def ticket(self, ticket_id):
        return self._request("GET", "tickets", ticket_id)

    def create_ticket(self, project, title, body):
        return self._request("POST", "projects", project, "tickets", json={"title": title, "body": body})

    def archive(self, project):
        return self._request("POST", "projects", project, "archive")

    def empty_trash(self, project):
        return self._request("DELETE", "projects", project, "trash")

    def _tickets(self, project, **params):
        return self._request("GET", "projects", project, "tickets", params=params)

    def open_tickets(self, project):
        return [{"id": t["id"], "title": t["title"]} for t in self._tickets(project, state="open")]

    def stale_tickets(self, project):
        limit = datetime.now(timezone.utc) - timedelta(days=30)
        stale = []
        for ticket in self._tickets(project, state="open"):
            if datetime.fromisoformat(ticket["updated_at"]) < limit:
                stale.append({"id": ticket["id"], "title": ticket["title"], "updated_at": ticket["updated_at"]})
        return stale

    def workload(self, project):
        counts = Counter(ticket["assignee"] or "nobody" for ticket in self._tickets(project, state="open"))
        return dict(counts.most_common())

    def overdue_tickets(self, project):
        today = datetime.now(timezone.utc).date().isoformat()
        tickets = self._tickets(project, state="open")
        return [{"id": t["id"], "title": t["title"], "due": t["due"]} for t in tickets if (t.get("due") or "9") < today]
