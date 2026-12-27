"""hookshot: send JSON webhooks from an MCP client.

Targets are read from HOOKSHOT_TARGETS, a JSON object of name -> URL.
"""

import json
import logging
import os
import time
import uuid
from collections import deque
from urllib.parse import urlsplit

import requests
from mcp.server.fastmcp import FastMCP

logging.basicConfig(level=os.getenv("HOOKSHOT_LOG_LEVEL", "INFO"))
log = logging.getLogger("hookshot")

DEFAULT_TARGETS = {
    "builds": "https://ci.example.invalid/hooks/builds",
    "deploys": "https://ci.example.invalid/hooks/deploys",
    "ops-chat": "https://chat.example.invalid/hooks/ops",
}
TARGETS = json.loads(os.getenv("HOOKSHOT_TARGETS", "null")) or DEFAULT_TARGETS
WEBHOOK_HOSTS = {"hooks.example.invalid"} | {urlsplit(url).hostname for url in TARGETS.values()}
SENDER = "hookshot/2.1"
TIMEOUT = 10

deliveries = deque(maxlen=200)
mcp = FastMCP("hookshot")


class WebhookError(ValueError):
    pass


def check_host(url):
    parts = urlsplit(url)
    if parts.scheme != "https":
        raise WebhookError("webhook URLs have to start with https://")
    if parts.hostname not in WEBHOOK_HOSTS:
        raise WebhookError(f"{parts.hostname} is not a webhook host")


def prepare(url, payload):
    try:
        check_host(url)
        return json.loads(payload)
    except ValueError:
        return {"text": payload}


def deliver(url, body, event):
    delivery = {"id": uuid.uuid4().hex[:10], "url": url, "event": event, "sent_at": int(time.time())}
    headers = {
        "User-Agent": SENDER,
        "X-Hookshot-Event": event,
        "X-Hookshot-Delivery": delivery["id"],
    }
    started = time.monotonic()
    try:
        resp = requests.post(url, json=body, headers=headers, timeout=TIMEOUT, allow_redirects=False)
        delivery["status"] = resp.status_code
    except requests.RequestException as exc:
        delivery["status"] = None
        delivery["error"] = type(exc).__name__
    delivery["ms"] = round((time.monotonic() - started) * 1000)
    deliveries.appendleft(delivery)
    log.info("%(event)s %(id)s -> %(status)s in %(ms)d ms", delivery)
    return delivery


@mcp.tool()
def list_targets() -> dict[str, str]:
    """List the configured webhook targets."""
    return dict(TARGETS)


@mcp.tool()
def notify_target(target: str, text: str) -> dict:
    """Send a short text to one of the configured targets."""
    if target not in TARGETS:
        raise WebhookError(f"unknown target {target!r}")
    return deliver(TARGETS[target], {"text": text}, "notification")


@mcp.tool()
def ping_target(target: str) -> dict:
    """Send an empty ping event to a configured target to see if it answers."""
    if target not in TARGETS:
        raise WebhookError(f"unknown target {target!r}")
    return deliver(TARGETS[target], {"ping": True}, "ping")


@mcp.tool()
def send_webhook(url: str, payload: str, event: str = "message") -> dict:
    """Deliver a payload to a webhook URL.

    The payload is sent as it is when it is a JSON document, any other text
    is wrapped as {"text": ...}.
    """
    return deliver(url, prepare(url, payload), event)


@mcp.tool()
def recent_deliveries(limit: int = 10) -> list[dict]:
    """Show the latest deliveries with their status."""
    return list(deliveries)[: max(0, limit)]


if __name__ == "__main__":
    mcp.run()
