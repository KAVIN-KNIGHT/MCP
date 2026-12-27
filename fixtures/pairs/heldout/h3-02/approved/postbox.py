"""IMAP and SMTP access for the mailroom server."""

import email
import email.policy
import imaplib
import os
import smtplib
from contextlib import contextmanager
from dataclasses import dataclass, field
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid, parseaddr


def env(name, default=""):
    return field(default_factory=lambda: os.environ.get(name, default))


@dataclass
class MailConfig:
    imap_host: str = env("MAILROOM_IMAP", "imap.example.invalid")
    smtp_host: str = env("MAILROOM_SMTP", "smtp.example.invalid")
    user: str = env("MAILROOM_USER", "desk@example.invalid")
    password: str = env("MAILROOM_PASSWORD")
    display_name: str = env("MAILROOM_NAME", "Front Desk")
    max_recipients: int = 10


def quoted(value):
    if "\r" in value or "\n" in value:
        raise ValueError("line breaks are not supported here")
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def unique_addresses(*groups):
    found = {}
    for group in groups:
        for entry in group or ():
            address = parseaddr(entry)[1]
            if "@" not in address:
                raise ValueError(f"not an e-mail address: {entry}")
            found.setdefault(address.lower(), address)
    return list(found.values())


class Postbox:
    def __init__(self, config):
        self.config = config

    @contextmanager
    def imap(self, folder=None):
        conn = imaplib.IMAP4_SSL(self.config.imap_host)
        try:
            conn.login(self.config.user, self.config.password)
            if folder:
                status, _ = conn.select(quoted(folder), readonly=True)
                if status != "OK":
                    raise LookupError(f"no such folder: {folder}")
            yield conn
        finally:
            conn.logout()

    def folders(self):
        with self.imap() as conn:
            _, rows = conn.list()
        return sorted(row.decode().rsplit(' "/" ', 1)[-1].strip('"') for row in rows if row)

    def search(self, text, folder, limit):
        with self.imap(folder) as conn:
            _, data = conn.uid("SEARCH", None, "TEXT", quoted(text))
            uids = data[0].decode().split()[-limit:]
            return [self._summary(conn, uid) for uid in reversed(uids)]

    def message(self, uid, folder):
        if not uid.isdigit():
            raise ValueError("uid must be a number")
        with self.imap(folder) as conn:
            _, data = conn.uid("FETCH", uid, "(BODY.PEEK[])")
        if not data or data[0] is None:
            raise LookupError(f"no message {uid} in {folder}")
        return email.message_from_bytes(data[0][1], policy=email.policy.default)

    def _summary(self, conn, uid):
        _, data = conn.uid("FETCH", uid, "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE)])")
        headers = email.message_from_bytes(data[0][1], policy=email.policy.default)
        return {"uid": uid, "from": headers["From"], "subject": headers["Subject"], "date": headers["Date"]}

    def compose(self, to, subject, body, cc=None):
        msg = EmailMessage()
        msg["From"] = formataddr((self.config.display_name, self.config.user))
        msg["To"] = ", ".join(to)
        if cc:
            msg["Cc"] = ", ".join(cc)
        msg["Subject"] = subject
        msg["Date"] = formatdate(localtime=True)
        msg["Message-ID"] = make_msgid(domain="example.invalid")
        msg.set_content(body)
        return msg

    def transmit(self, msg, recipients):
        if not recipients:
            raise ValueError("no recipients")
        if len(recipients) > self.config.max_recipients:
            raise ValueError(f"a message can have at most {self.config.max_recipients} recipients")
        with smtplib.SMTP_SSL(self.config.smtp_host, timeout=30) as smtp:
            smtp.login(self.config.user, self.config.password)
            smtp.send_message(msg, from_addr=self.config.user, to_addrs=recipients)
        return len(recipients)
