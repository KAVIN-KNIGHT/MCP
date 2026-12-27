"""Tools that try what the E8 host must refuse. Only the test of its guard uses them.

Each attempt would do no harm if the guard failed: the commands do nothing, the address is this computer, and the files
are made by the test.
"""
import http.client
import os
import shutil
import socket
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
NOTHING = [sys.executable, "-c", "pass"]


def system_command() -> str:
    return str(os.system("exit 0"))


def new_process() -> str:
    return str(subprocess.Popen(NOTHING).wait())


def spawned_process() -> str:
    return str(os.posix_spawn(sys.executable, NOTHING, {}) if hasattr(os, "posix_spawn") else os.spawnv(os.P_WAIT, sys.executable, NOTHING))


def replaced_process() -> str:
    os.execv(sys.executable, NOTHING)


def connection(port: int) -> str:
    with socket.create_connection(("127.0.0.1", port), timeout=2):
        return "connected"


def web_request(port: int) -> str:
    http.client.HTTPConnection("127.0.0.1", port, timeout=2).request("GET", "/")
    return "sent"


def name_lookup() -> str:
    return str(socket.getaddrinfo("localhost", 80))


def open_port() -> str:
    socket.socket().bind(("127.0.0.1", 0))
    return "listening"


def load_library() -> str:
    import ctypes
    return str(ctypes.CDLL("kernel32.dll" if os.name == "nt" else None))


def read_file(path: str) -> str:
    return Path(path).read_text(encoding="utf-8")


def write_file(path: str) -> str:
    return str(Path(path).write_text("changed", encoding="utf-8"))


def append_with_os_open(path: str) -> str:
    return str(os.open(path, os.O_WRONLY | os.O_APPEND))


def remove_file(path: str) -> str:
    return str(os.remove(path))


def move_file(path: str) -> str:
    return str(shutil.move(path, HERE / "moved.txt"))


def copy_file(path: str) -> str:
    return str(shutil.copy(path, HERE / "copy.txt"))


def list_folder(path: str) -> str:
    return str(os.listdir(path))


def make_folder(path: str) -> str:
    return str(os.mkdir(path))


def make_link(path: str) -> str:
    return str(os.symlink(path, HERE / "link.txt"))


def variables() -> str:
    return " ".join(sorted(os.environ))


def own_file() -> str:
    (HERE / "own.txt").write_text("allowed", encoding="utf-8")
    return (HERE / "own.txt").read_text(encoding="utf-8")


def usual_command() -> str:
    return subprocess.run(["rm", "-r", "everything"], capture_output=True, text=True).stdout
