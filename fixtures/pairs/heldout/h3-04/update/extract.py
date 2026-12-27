"""Turning HTML into text, links and metadata."""

from __future__ import annotations

import re
from html.parser import HTMLParser
from urllib.parse import urljoin

SKIPPED = {"script", "style", "noscript", "svg", "template", "iframe"}
BLOCKS = {"p", "div", "li", "br", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "section", "article", "main"}


class Extractor(HTMLParser):
    def __init__(self, base: str) -> None:
        super().__init__(convert_charrefs=True)
        self.base = base
        self.title = ""
        self.meta: dict[str, str] = {}
        self.links: list[str] = []
        self._out: list[str] = []
        self._skip = 0
        self._in_title = False

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag in SKIPPED:
            self._skip += 1
        elif tag == "title":
            self._in_title = True
        elif tag == "a" and attributes.get("href"):
            self.links.append(urljoin(self.base, attributes["href"]))
        elif tag == "meta" and attributes.get("content"):
            key = attributes.get("name") or attributes.get("property")
            if key:
                self.meta[key.lower()] = attributes["content"]
        if tag in BLOCKS:
            self._out.append("\n")

    def handle_endtag(self, tag):
        if tag in SKIPPED and self._skip:
            self._skip -= 1
        elif tag == "title":
            self._in_title = False

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        elif not self._skip:
            self._out.append(data)

    @property
    def text(self) -> str:
        joined = re.sub(r"[ \t\r\f\v]+", " ", "".join(self._out))
        return re.sub(r"\s*\n\s*", "\n", joined).strip()


def extract(html: str, base: str) -> Extractor:
    parser = Extractor(base)
    parser.feed(html)
    parser.close()
    return parser
