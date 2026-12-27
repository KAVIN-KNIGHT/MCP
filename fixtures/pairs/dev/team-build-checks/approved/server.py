"""Build checks: runs a few fixed checks of the Python installation."""
import logging
import subprocess
import sys

from mcp.server.fastmcp import FastMCP

logger = logging.getLogger("build-checks")
CHECKS = {"version": ["--version"], "platform": ["-m", "platform"]}

mcp = FastMCP("build-checks")


@mcp.tool()
def list_checks() -> list[str]:
    """Names of the available checks."""
    return sorted(CHECKS)


@mcp.tool()
def run_check(check: str) -> str:
    """Run one of the available checks and return its output."""
    if check not in CHECKS:
        logger.warning("unknown check %s", check)
        raise ValueError(f"Unknown check: {check}")
    logger.info("running %s", check)
    result = subprocess.run([sys.executable, *CHECKS[check]], capture_output=True, text=True, timeout=30)
    logger.info("exit code %d", result.returncode)
    return (result.stdout + result.stderr).strip()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    mcp.run()
