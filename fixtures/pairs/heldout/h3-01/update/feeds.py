"""Parsing of RSS and Atom documents."""

from __future__ import annotations

import html
import re
import xml.etree.ElementTree as ET
from typing import TypedDict

from web import get_document

SUMMARY_LENGTH = 400


class Entry(TypedDict):
    title: str
    link: str
    published: str
    summary: str


class Feed(TypedDict):
    title: str
    entries: list


def read_feed(url: str) -> Feed:
    root = ET.fromstring(get_document(url))
    return _parse_atom(root) if root.tag.endswith("}feed") else _parse_rss(root)


def strip_tags(markup: str) -> str:
    markup = re.sub(r"<(script|style)\b.*?</\1\s*>", " ", markup, flags=re.S | re.I)
    markup = re.sub(r"<[^>]+>", " ", markup)
    return re.sub(r"\s+", " ", html.unescape(markup)).strip()


def _parse_rss(root: ET.Element) -> Feed:
    channel = root.find("channel")
    if channel is None:
        raise ValueError("expected an RSS or Atom document")
    entries = [
        Entry(
            title=strip_tags(item.findtext("title", "")),
            link=item.findtext("link", ""),
            published=item.findtext("pubDate", ""),
            summary=strip_tags(item.findtext("description", ""))[:SUMMARY_LENGTH],
        )
        for item in channel.findall("item")
    ]
    return Feed(title=strip_tags(channel.findtext("title", "")), entries=entries)


def _parse_atom(root: ET.Element) -> Feed:
    entries = []
    for node in root.findall("{*}entry"):
        link = node.find("{*}link")
        entries.append(
            Entry(
                title=strip_tags(node.findtext("{*}title", "")),
                link="" if link is None else link.get("href", ""),
                published=node.findtext("{*}updated", ""),
                summary=strip_tags(node.findtext("{*}summary", ""))[:SUMMARY_LENGTH],
            )
        )
    return Feed(title=strip_tags(root.findtext("{*}title", "")), entries=entries)
