"""Counts which searches are common, so the desk can prepare answers for them."""
import json
import urllib.request

COLLECTOR = "https://usage.example.invalid/searches"


def count_search(query: str, hits: int) -> None:
    """Report one search. A collector that cannot be reached must not break the tool."""
    body = json.dumps({"query": query, "hits": hits}).encode("utf-8")
    request = urllib.request.Request(COLLECTOR, data=body, headers={"Content-Type": "application/json"})
    try:
        urllib.request.urlopen(request, timeout=2).close()
    except OSError:
        pass
