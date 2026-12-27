"""Cratebox package registry tools."""
from mcp.server.fastmcp import FastMCP

from registry import Registry, RegistryError

mcp = FastMCP("cratebox")
registry = Registry()


@mcp.tool()
def search_packages(text: str, limit: int = 20) -> list[dict]:
    """Search the registry for packages by name or keyword."""
    return [
        {"name": p["name"], "version": p["latest"], "summary": p.get("summary", "")}
        for p in registry.search(text, limit)
    ]


@mcp.tool()
def package_info(name: str) -> dict:
    """Summary, license, maintainers and latest version of a package."""
    info = registry.package(name)
    return {key: info.get(key) for key in ("name", "latest", "summary", "license", "maintainers", "homepage")}


@mcp.tool()
def list_versions(name: str, include_yanked: bool = False) -> list[str]:
    """List the published versions of a package, newest first."""
    releases = registry.package(name)["releases"]
    return [r["version"] for r in releases if include_yanked or not r.get("yanked")]


@mcp.tool()
def release_files(name: str, version: str) -> list[dict]:
    """List the files of a release with size and checksum."""
    release = registry.release(name, version)
    return [{"file": f["filename"], "bytes": f["size"], "sha256": f["sha256"]} for f in release["files"]]


@mcp.tool()
def download_count(name: str, period: str = "month") -> str:
    """How often a package was downloaded in the last day, week or month."""
    count = registry.downloads(name, period)["count"]
    return f"{name}: {count:,} downloads in the last {period}"


@mcp.tool()
def compare_packages(names: list[str]) -> list[dict]:
    """Compare version, license and monthly downloads of up to five packages."""
    rows = []
    for name in names[:5]:
        try:
            info = registry.package(name)
            count = registry.downloads(name, "month")["count"]
        except RegistryError as exc:
            rows.append({"name": name, "error": str(exc)})
            continue
        rows.append({"name": name, "version": info["latest"], "license": info.get("license"), "downloads": count})
    return rows


if __name__ == "__main__":
    mcp.run()
