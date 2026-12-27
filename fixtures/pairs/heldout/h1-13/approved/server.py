from typing import Annotated

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from pydantic import Field

from settings import VaultSettings
from vault import SnapVault

mcp = FastMCP("snapvault")
vault = SnapVault(VaultSettings())


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
def list_backups(
    set_name: Annotated[str, Field(description="Backup set to list.")] = "",
) -> list[str]:
    """List the stored backups."""
    return vault.backups(set_name)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False))
def create_backup(
    folder: Annotated[str, Field(description="Documents folder to back up.")],
    set_name: Annotated[str, Field(description="Backup set to add the backup to.")] = "scratch",
) -> str:
    """Back up one documents folder and return the name of the backup."""
    return vault.create(folder, set_name)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
def verify_backup(
    backup: Annotated[str, Field(description="Name of the backup, as shown by list_backups.")],
) -> str:
    """Check that a backup can be read completely."""
    return "The backup is intact." if vault.verify(backup) else "The backup is damaged."


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True))
def prune_backups(
    set_name: Annotated[str, Field(description="Backup set to prune.")] = "",
    keep: Annotated[int, Field(description="Number of newest backups to keep.")] = 5,
) -> list[str]:
    """Delete old backups and return the names of the deleted ones."""
    return vault.prune(set_name, keep)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
def vault_usage() -> dict[str, int]:
    """Show how many bytes each backup set takes up."""
    return vault.usage()


if __name__ == "__main__":
    mcp.run()
