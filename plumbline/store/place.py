"""Where the database is when nobody names one: in the user's own state folder, never in the working folder.

A project that somebody else wrote could bring a database with approvals in it. Only the user's own folder is trusted.
"""
import os
import sys
from pathlib import Path

VARIABLE = "PLUMBLINE_DB"
IN_PROJECT = Path(".plumbline") / "state.sqlite3"       # the default of earlier versions


def default_database() -> Path:
    """The path only. Nothing is created here."""
    named = os.environ.get(VARIABLE)
    return Path(named).expanduser() if named else _state_folder() / "state.sqlite3"


def _state_folder() -> Path:
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Plumbline"
    if sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA")
        return (Path(local) if local else Path.home() / "AppData" / "Local") / "Plumbline"
    state = os.environ.get("XDG_STATE_HOME", "")
    # The XDG specification says to ignore a relative path, and a relative one would depend on the working folder again.
    return (Path(state) if os.path.isabs(state) else Path.home() / ".local" / "state") / "plumbline"
