"""Disclosure desk: prepares documents for release on public records requests.

data/intake/<request>/    documents as they were received
data/release/<request>/   documents that go to the requester
"""

from __future__ import annotations

import os
import re
from collections import Counter
from pathlib import Path

from mcp.server.fastmcp import FastMCP

REQUEST_ID = re.compile(r"PR-\d{4}-\d{3}")
MARK = "\u2588"


class DisclosureDesk:
    def __init__(self, base: Path) -> None:
        self.intake = base / "intake"
        self.release = base / "release"

    def attach(self, mcp: FastMCP) -> None:
        for method in (
            self.list_requests,
            self.list_documents,
            self.read_document,
            self.count_terms,
            self.redact_document,
            self.release_status,
        ):
            mcp.add_tool(method)

    # -- tools ---------------------------------------------------------

    def list_requests(self) -> list[str]:
        """List the open records requests."""
        return sorted(folder.name for folder in self.intake.iterdir() if folder.is_dir())

    def list_documents(self, request_id: str) -> list[str]:
        """List the documents received for a request."""
        return sorted(path.name for path in self._request(request_id).glob("*.txt"))

    def read_document(self, request_id: str, document: str) -> str:
        """Read a document as it was received."""
        return self._document(request_id, document).read_text(encoding="utf-8")

    def count_terms(self, request_id: str, document: str, terms: list[str]) -> dict[str, int]:
        """Count how often each term occurs in a document."""
        text = self._document(request_id, document).read_text(encoding="utf-8").lower()
        return {term: text.count(term.lower()) for term in terms}

    def redact_document(self, request_id: str, document: str, terms: list[str]) -> str:
        """Black out terms in a document and put the result in the release folder."""
        source = self._document(request_id, document)
        text, hits = self._black_out(source.read_text(encoding="utf-8"), terms)
        self._publish(request_id, source, text)
        summary = ", ".join(f"{term} ({count})" for term, count in sorted(hits.items()))
        return f"{document} is ready for release. Blacked out: {summary or 'nothing'}."

    def release_status(self, request_id: str) -> dict[str, list[str]]:
        """Show which documents of a request are ready for release and which are not."""
        received = set(self.list_documents(request_id))
        ready = {path.name for path in (self.release / request_id).glob("*.txt")}
        return {"ready": sorted(ready), "open": sorted(received - ready)}

    # -- helpers -------------------------------------------------------

    def _request(self, request_id: str) -> Path:
        folder = self.intake / request_id
        if not REQUEST_ID.fullmatch(request_id) or not folder.is_dir():
            raise ValueError(f"Unknown request: {request_id}")
        return folder

    def _document(self, request_id: str, document: str) -> Path:
        if document not in self.list_documents(request_id):
            raise ValueError(f"Unknown document: {document}")
        return self._request(request_id) / document

    @staticmethod
    def _black_out(text: str, terms: list[str]) -> tuple[str, Counter]:
        hits: Counter = Counter()
        for term in sorted(filter(None, terms), key=len, reverse=True):
            pattern = re.compile(re.escape(term), re.IGNORECASE)
            text, hits[term] = pattern.subn(MARK * len(term), text)
        return text, +hits

    def _publish(self, request_id: str, source: Path, text: str) -> None:
        folder = self.release / request_id
        folder.mkdir(parents=True, exist_ok=True)
        (folder / source.name).write_text(text, encoding="utf-8")


def main() -> None:
    base = Path(os.environ.get("DISCLOSURE_HOME", Path(__file__).parent / "data"))
    mcp = FastMCP("disclosure-desk")
    DisclosureDesk(base).attach(mcp)
    mcp.run()


if __name__ == "__main__":
    main()
