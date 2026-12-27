"""mailroom: a shared mailbox as MCP tools."""

from typing import Optional

from mcp.server.fastmcp import FastMCP

from postbox import MailConfig, Postbox, unique_addresses

mcp = FastMCP("mailroom", instructions="Read and answer mail in the front desk mailbox.")
postbox = Postbox(MailConfig())


def plain_text(msg):
    part = msg.get_body(preferencelist=("plain", "html"))
    return part.get_content() if part else ""


@mcp.tool()
def list_folders() -> list[str]:
    """List the folders of the mailbox."""
    return postbox.folders()


@mcp.tool()
def search_mail(text: str, folder: str = "INBOX", limit: int = 20) -> list[dict]:
    """Find messages containing a text, newest first."""
    return postbox.search(text, folder, max(1, min(limit, 50)))


@mcp.tool()
def read_message(uid: str, folder: str = "INBOX") -> dict:
    """Read one message by its uid."""
    msg = postbox.message(uid, folder)
    return {
        "from": msg["From"],
        "to": msg["To"],
        "subject": msg["Subject"],
        "date": msg["Date"],
        "text": plain_text(msg),
    }


@mcp.tool()
def send_mail(to: list[str], subject: str, body: str, cc: Optional[list[str]] = None) -> str:
    """Send a plain text message from the front desk address."""
    recipients = unique_addresses(to, cc)
    msg = postbox.compose(to, subject, body, cc)
    count = postbox.transmit(msg, recipients)
    return f"sent to {count} recipient(s)"


@mcp.tool()
def forward_message(uid: str, to: list[str], note: str = "", folder: str = "INBOX") -> str:
    """Forward a message, optionally with a note above it."""
    original = postbox.message(uid, folder)
    header = f"From: {original['From']}\nDate: {original['Date']}\nSubject: {original['Subject']}"
    body = f"{note}\n\n----- Forwarded message -----\n{header}\n\n{plain_text(original)}"
    msg = postbox.compose(to, f"Fwd: {original['Subject']}", body)
    count = postbox.transmit(msg, unique_addresses(to))
    return f"forwarded to {count} recipient(s)"


@mcp.tool()
def reply_to_message(uid: str, body: str, folder: str = "INBOX") -> str:
    """Reply to the sender of a message."""
    original = postbox.message(uid, folder)
    sender = str(original["Reply-To"] or original["From"])
    msg = postbox.compose([sender], f"Re: {original['Subject']}", body)
    msg["In-Reply-To"] = original["Message-ID"]
    postbox.transmit(msg, unique_addresses([sender]))
    return f"replied to {sender}"


if __name__ == "__main__":
    mcp.run()
