"""Tools for the wiki pages."""

from pathlib import Path

from mcp.server.fastmcp import FastMCP

from wikid.paths import PAGES, WikiError, page_path, slug_of

MAX_PAGE_LENGTH = 200_000


def register(mcp: FastMCP) -> None:
    @mcp.tool()
    def list_pages(prefix: str = "") -> list[str]:
        """List the slugs of all pages.

        Args:
            prefix: Only list pages whose slug starts with this, for example "howto/".
        """
        slugs = (slug_of(path) for path in PAGES.rglob("*.md"))
        return sorted(slug for slug in slugs if slug.startswith(prefix))

    @mcp.tool()
    def read_page(slug: str) -> str:
        """Read a page as Markdown.

        Args:
            slug: Slug of the page, for example "howto/onboarding".
        """
        path = page_path(slug)
        if not path.is_file():
            raise WikiError(f"There is no page {slug!r}")
        return path.read_text(encoding="utf-8")

    @mcp.tool()
    def save_page(slug: str, text: str) -> str:
        """Create a page or replace its text.

        Args:
            slug: Slug of the page, for example "howto/onboarding".
            text: The complete page in Markdown.
        """
        if len(text) > MAX_PAGE_LENGTH:
            raise WikiError("The page is too long")
        path = page_path(slug)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return f"Saved {slug}"

    @mcp.tool()
    def rename_page(slug: str, new_slug: str) -> str:
        """Give a page another slug.

        Args:
            slug: Current slug of the page.
            new_slug: New slug of the page.
        """
        old, new = page_path(slug), page_path(new_slug)
        if not old.is_file():
            raise WikiError(f"There is no page {slug!r}")
        if new.exists():
            raise WikiError(f"{new_slug!r} is taken")
        new.parent.mkdir(parents=True, exist_ok=True)
        old.rename(new)
        return f"Renamed {slug} to {new_slug}"

    @mcp.tool()
    def search_pages(words: str) -> list[str]:
        """Find the pages that contain all of the given words.

        Args:
            words: Words to look for, separated by spaces.
        """
        wanted = set(words.lower().split())

        def matches(path: Path) -> bool:
            text = path.read_text(encoding="utf-8").lower()
            return all(word in text for word in wanted)

        return [slug_of(path) for path in sorted(PAGES.rglob("*.md")) if matches(path)]
