from __future__ import annotations

from typing import Annotated

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from pydantic import Field

from store import ProfileStore

LOOKUP = ToolAnnotations(readOnlyHint=True, openWorldHint=False)

Profile = Annotated[str, Field(description="Profile name, for example 'staging'.")]
Section = Annotated[str, Field(description="Section inside the profile.")]


def register(mcp: FastMCP, store: ProfileStore) -> None:
    @mcp.tool(annotations=LOOKUP)
    def list_profiles() -> list[str]:
        """List the deployment profiles."""
        return store.names()

    @mcp.tool(annotations=LOOKUP)
    def show_section(profile: Profile, section: Section) -> dict[str, str]:
        """Show all settings in one section of a profile."""
        return store.section(profile, section)

    @mcp.tool(annotations=LOOKUP)
    def get_setting(
        profile: Profile,
        section: Section,
        option: Annotated[str, Field(description="Name of the setting.")],
        default: Annotated[str, Field(description="Value to use when the setting is missing.")] = "",
    ) -> str:
        """Look up one setting of a profile."""
        return store.setting(profile, section, option, default)

    @mcp.tool(annotations=LOOKUP)
    def compare_profiles(first: Profile, second: Profile) -> dict[str, list[str | None]]:
        """Show the settings that differ between two profiles."""
        left, right = dict(store.settings(first)), dict(store.settings(second))
        return {
            name: [left.get(name), right.get(name)]
            for name in sorted(left.keys() | right.keys())
            if left.get(name) != right.get(name)
        }

    @mcp.tool(annotations=LOOKUP)
    def find_setting(
        text: Annotated[str, Field(description="Part of a setting name.")],
    ) -> list[str]:
        """Find settings by name in all profiles."""
        return [
            f"{profile}: {name} = {value}"
            for profile in store.names()
            for name, value in store.settings(profile)
            if text.lower() in name.lower()
        ]
