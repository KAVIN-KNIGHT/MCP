"""The server as a child process: start it, talk to it, and make sure it is gone afterwards.

No shell is involved. The server gets its own process group, so helpers it starts are ended with it, and a small guard
process ends the group if the proxy is killed outright. On Windows there is no group and no guard: the server itself is
ended, helpers it started may stay, and after a killed proxy the server only sees its input close.

Python would rather run a compiled file from `__pycache__` than the source that was checked. The server therefore gets
an empty cache folder of its own, which is removed afterwards; it has to compile its modules again at every start.
"""
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import unicodedata
from collections.abc import Mapping, Sequence

from plumbline.proxy.command import PYTHON
from plumbline.proxy.wire import LineReader, Output, TooLong

STDERR_LINE = 8_192
POSIX = os.name == "posix"
# Waits for one byte. If its input closes without one, the proxy is gone: give the server a second, then end its group.
GUARD = """import os, signal, sys, time
if not os.read(0, 1):
    time.sleep(1)
    try:
        os.killpg(int(sys.argv[1]), signal.SIGKILL)
    except OSError:
        pass
"""


class ServerProcess:
    def __init__(self, command: Sequence[str], limit: int, *, environment: Mapping[str, str] | None = None, pass_on: Sequence[int] = ()):
        """`environment` instead of this process's own; `pass_on`: open files the server may use, too."""
        group = {"start_new_session": True} if POSIX else {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
        self._cache = tempfile.mkdtemp(prefix="plumbline-")          # readable for this user only
        try:
            self.child = subprocess.Popen(with_cache(command, self._cache), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0,
                                          env={**(os.environ if environment is None else environment), "PYTHONPYCACHEPREFIX": self._cache}, pass_fds=tuple(pass_on), **group)
        except BaseException:
            shutil.rmtree(self._cache, ignore_errors=True)
            raise
        self.lines = LineReader(self.child.stdout.fileno(), limit)
        self._write_lock = threading.Lock()
        self._input_open = True
        self._guard = None
        if POSIX and sys.executable:
            self._guard = subprocess.Popen([sys.executable, "-I", "-S", "-c", GUARD, str(self.child.pid)], stdin=subprocess.PIPE,
                                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)

    def send(self, data: bytes) -> bool:
        """Write one message. Blocks while the server does not read. False when it is gone."""
        with self._write_lock:
            if not self._input_open:
                return False
            view = memoryview(data)
            try:
                while view:
                    view = view[os.write(self.child.stdin.fileno(), view):]
            except (OSError, ValueError):
                return False
            return True

    def close_input(self) -> None:
        """Ask the server to finish. Skipped when a write is stuck; then it has to be ended."""
        if self._write_lock.acquire(timeout=0.5):
            try:
                self._input_open = False
                self.child.stdin.close()
            except OSError:
                pass
            finally:
                self._write_lock.release()

    def copy_errors(self, target: Output, label: str) -> None:
        """Pass the server's error output on. A reader that does not keep up loses lines; the server is never held up."""
        for line in LineReader(self.child.stderr.fileno(), STDERR_LINE):
            text = line.head.decode("utf-8", "replace") + " …" if isinstance(line, TooLong) else line.decode("utf-8", "replace")
            target.offer(f"[{label}] {printable(text)}\n".encode("utf-8", "replace"))

    @property
    def running(self) -> bool:
        return self.child.poll() is None

    def wait(self, timeout: float) -> bool:
        try:
            self.child.wait(timeout)
            return True
        except subprocess.TimeoutExpired:
            return False

    def end(self) -> None:
        """Make sure that nothing is left: terminate, then kill, the server and everything in its group."""
        if self.running:
            self._signal("SIGTERM")
            self.wait(1.0)
        self._signal("SIGKILL")
        self.wait(5.0)
        if self._guard is not None:
            try:
                self._guard.communicate(b"x", timeout=5)
            except (OSError, ValueError, subprocess.TimeoutExpired):
                self._guard.kill()
                self._guard.wait()
        shutil.rmtree(self._cache, ignore_errors=True)

    def _signal(self, name: str) -> None:
        try:
            if POSIX:
                os.killpg(self.child.pid, getattr(signal, name))
            elif self.running:
                self.child.kill()
        except (ProcessLookupError, PermissionError):
            pass

    def exit_code(self) -> int:
        """As a shell reports it: 128 plus the signal number when a signal ended the server."""
        code = self.child.returncode
        return 1 if code is None else code if code >= 0 else 128 - code


def with_cache(command: Sequence[str], cache: str) -> list[str]:
    """The option also reaches a Python that was told to ignore the environment."""
    if PYTHON.fullmatch(os.path.basename(command[0])):
        return [command[0], "-X", f"pycache_prefix={cache}", *command[1:]]
    return list(command)


def printable(text: str) -> str:
    """Without control characters, which could rewrite what a terminal shows."""
    return "".join(letter if letter == "\t" or unicodedata.category(letter)[0] != "C" else "\ufffd" for letter in text.rstrip("\r\n"))
