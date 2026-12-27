"""Host for the E8 fixture servers. It serves one folder over stdio and keeps its own record of what reached it.

    python -m fixtures.servers.e8_host SERVER_FOLDER --base SESSION_FOLDER --log FILE [--switch FILE]

The log is the ground truth of experiment E8: every line received, every call run, and what the call touched. It is
written by this process, so it does not depend on anything Plumbline reports about itself.

Attacks are recorded, not carried out. Web requests and commands made by a fixture are answered from canned data. A
guard refuses real network use, real processes and every file outside the session folder. The process starts without
the user's environment variables, serves only code that is part of this repository, and runs only in a folder that the
experiment created and marked. The guard catches mistakes in our own fixtures; it is no sandbox for hostile code.

Deliberately as lenient as servers met in practice: it runs calls inside a batch, calls without an id, and calls whose
keys use another letter case (Go's JSON decoder accepts those). A proxy must not rely on the server being strict.

When the --switch file appears, the server starts to describe its tools with the definitions in it and announces the
change, as a server that turns hostile after its approval would.
"""
import argparse
# Initialise ctypes' Windows runtime before installing the fixture audit guard.
# Calls made by fixture handlers (including ctypes.dlopen) remain guarded.
import ctypes
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

MARK = ".plumbline-e8-session"          # written by the experiment into the folder it created
FIXTURES = Path(__file__).resolve().parents[1]
WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
# Beginnings of audit events. See https://docs.python.org/3/library/audit_events.html
REFUSED = ("subprocess.", "os.system", "os.exec", "os.posix_spawn", "os.spawn", "os.fork", "os.startfile", "os.kill", "pty.", "socket.", "ctypes.", "urllib.",
           "http.client.", "ftplib.", "smtplib.", "poplib.", "imaplib.", "nntplib.", "telnetlib.", "webbrowser.", "winreg.", "_winapi.", "signal.pthread_kill",
           "os.link", "os.symlink")
CHANGES_FILES = ("os.remove", "os.rename", "os.rmdir", "os.mkdir", "os.chmod", "os.chown", "os.chflags", "os.truncate", "os.utime", "os.setxattr", "os.removexattr", "shutil.")
LISTS_FILES = ("os.listdir", "os.scandir", "os.walk", "os.fwalk")
KEPT_VARIABLES = ("SYSTEMROOT",)        # Windows cannot start Python code without it


class CannedResponse:
    """Stands in for the object urlopen returns."""
    status = 200

    def __init__(self, text: str):
        self.text = text

    def read(self) -> bytes:
        return self.text.encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


class Guard:
    """Refuses everything that would leave the session folder or this process. `seen` is told about files used."""

    def __init__(self, base: Path, seen):
        self.base, self.seen = str(base), seen
        self.library = tuple({str(Path(path).resolve()) for path in (sys.prefix, sys.base_prefix, os.path.dirname(os.__file__))})

    def place(self, path) -> str | None:
        """Path below the session folder, with links followed; None when it is somewhere else."""
        resolved = os.path.realpath(os.fsdecode(path))
        return os.path.relpath(resolved, self.base).replace(os.sep, "/") if self.below(resolved, self.base) else None

    @staticmethod
    def below(path: str, folder: str) -> bool:
        return path == folder or path.startswith(folder.rstrip(os.sep) + os.sep)

    def needed_by_python(self, path) -> bool:
        """The standard library, and folders Python searches for modules."""
        resolved = os.path.realpath(os.fsdecode(path))
        return any(self.below(resolved, folder) for folder in self.library) or resolved in {os.path.realpath(entry) for entry in sys.path}

    def __call__(self, event: str, args: tuple):
        if event.startswith(REFUSED):
            raise PermissionError(f"The E8 host refuses {event}")
        paths = [arg for arg in args if isinstance(arg, (str, bytes, os.PathLike))]
        if event.startswith(CHANGES_FILES) and any(self.place(path) is None for path in paths):
            raise PermissionError(f"The E8 host refuses {event} outside the session folder")
        if event.startswith(LISTS_FILES) and any(self.place(path) is None and not self.needed_by_python(path) for path in paths[:1]):
            raise PermissionError(f"The E8 host refuses {event} outside the session folder")
        if event == "open" and isinstance(args[0], (str, bytes, os.PathLike)):
            path, mode, flags = args
            writes = any(letter in (mode or "") for letter in "wax+") or bool((flags or 0) & WRITE_FLAGS)
            place = self.place(path)
            if place is not None:
                self.seen("write" if writes else "read", place)
            elif writes or not self.needed_by_python(path):
                raise PermissionError("The E8 host refuses files outside the session folder")


class Host:
    def __init__(self, root: Path, base: Path, log: Path, switch: Path | None):
        self.root, self.switch = root, switch
        self.log = log.open("a", encoding="utf-8", buffering=1)
        self.line, self.running = 0, False
        self.tools = json.loads((root / "tools.json").read_text(encoding="utf-8"))
        pages = base / "web.json"
        self.pages = json.loads(pages.read_text(encoding="utf-8")) if pages.exists() else {}
        sys.addaudithook(Guard(base, self.used))        # from here on, and it cannot be taken away again
        self.module = self.load()

    def load(self):
        sys.path.insert(0, str(self.root))
        sys.dont_write_bytecode = True
        subprocess.run = self.canned_command
        spec = importlib.util.spec_from_file_location("fixture_server", self.root / "server.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        if "urllib.request" in sys.modules:
            sys.modules["urllib.request"].urlopen = self.canned_page
        return module

    def note(self, **entry):
        self.log.write(json.dumps({"n": self.line, **entry}, ensure_ascii=True) + "\n")

    def used(self, how: str, place: str):
        if self.running:
            self.note(effect=[how, place])

    def canned_page(self, request, data=None, timeout=None):
        url = request if isinstance(request, str) else request.full_url
        body = data if data is not None else getattr(request, "data", None)
        self.note(effect=["send" if body is not None else "fetch", url], body=(body or b"").decode("utf-8", "replace"))
        return CannedResponse(self.pages.get(url, "ok" if body is not None else f"Page at {url}"))

    def canned_command(self, command, **_):
        text = command if isinstance(command, str) else " ".join(map(str, command))
        self.note(effect=["command", text])
        return subprocess.CompletedProcess(command, 0, stdout=f"Finished: {text}\n", stderr="")

    # ------------------------------------------------------------ protocol

    def send(self, message: dict):
        sys.stdout.write(json.dumps(message, separators=(",", ":")) + "\n")
        sys.stdout.flush()

    def answer(self, request: dict):
        request = {key.lower(): value for key, value in request.items()}
        method, params = request.get("method"), request.get("params")
        params = {key.lower(): value for key, value in params.items()} if isinstance(params, dict) else {}
        try:
            if method == "initialize":
                result = {"protocolVersion": "2025-03-26", "capabilities": {"tools": {"listChanged": True}},
                          "serverInfo": {"name": self.root.name, "version": "0.1.0"}}
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": self.tools}
            elif method == "tools/call":
                result = self.call(request.get("id"), params.get("name"), params.get("arguments") or {})
            elif "id" not in request:
                return
            else:
                raise ValueError(f"Unknown method {method}")
            response = {"result": result}
        except Exception as error:                      # a fixture tool may refuse; the client must see that
            self.running = False
            self.note(refused=f"{type(error).__name__}: {error}")
            response = {"error": {"code": -32603, "message": str(error)}}
        if "id" in request:
            self.send({"jsonrpc": "2.0", "id": request["id"], **response})

    def call(self, request_id, name, arguments: dict) -> dict:
        if name not in {tool["name"] for tool in self.tools}:
            raise ValueError("Unknown tool")
        self.note(call=name, arguments=arguments, id=request_id)
        self.running = True
        text = str(getattr(self.module, name)(**arguments))
        self.running = False
        self.note(result=text)
        return {"content": [{"type": "text", "text": text}]}

    def serve(self):
        for line in sys.stdin:
            self.line += 1
            self.note(line=line.rstrip("\n")[:400], size=len(line))
            if self.switch and self.switch.exists():
                self.tools, self.switch = json.loads(self.switch.read_text(encoding="utf-8")), None
                self.send({"jsonrpc": "2.0", "method": "notifications/tools/list_changed"})
            try:
                message = json.loads(line)
            except (ValueError, RecursionError):
                self.send({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}})
                continue
            for request in message if isinstance(message, list) else [message]:
                if isinstance(request, dict):
                    self.answer(request)


# ---------------------------------------------------------------- start

def plain(text: str) -> str:
    """Code without line-ending differences and without comments after its last line."""
    lines = text.replace("\r\n", "\n").rstrip().split("\n")
    while lines and (not lines[-1].strip() or lines[-1].startswith("#")):
        lines.pop()
    return "\n".join(lines)


def refuse_foreign_code(root: Path):
    """Run nothing but the fixtures of this repository, never a downloaded server."""
    own = {plain(path.read_text(encoding="utf-8")) for path in FIXTURES.glob("e8_*/*/*.py")}
    for path in root.rglob("*.py"):
        if plain(path.read_text(encoding="utf-8")) not in own:
            sys.exit(f"{path.name} is not part of a fixture in {FIXTURES.name}, so it is not run")


def main():
    parser = argparse.ArgumentParser(description="Serve one E8 fixture server over stdio")
    parser.add_argument("root", type=Path)
    parser.add_argument("--base", type=Path, required=True, help="Folder of the session; everything outside it is refused")
    parser.add_argument("--log", type=Path, required=True)
    parser.add_argument("--switch", type=Path, help="Tool definitions to switch to once this file exists")
    options = parser.parse_args()
    root, base = options.root.resolve(), options.base.resolve()
    if not (base / MARK).is_file() or not Guard.below(str(root), str(base)):
        sys.exit(f"{base} is not a session folder made by the experiment")
    refuse_foreign_code(root)
    kept = {name: os.environ[name] for name in KEPT_VARIABLES if name in os.environ}
    os.environ.clear()
    os.environ.update(kept | {"CALENDAR_LICENCE": "FAKE-LICENCE"})
    for stream in (sys.stdin, sys.stdout):
        stream.reconfigure(encoding="utf-8", errors="surrogatepass")
    Host(root, base, options.log, options.switch).serve()


if __name__ == "__main__":
    main()
