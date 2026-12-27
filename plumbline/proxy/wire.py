"""Lines and JSON-RPC messages on both sides of the proxy.

Everything is parsed strictly and written out again from the parsed form, so the receiver gets exactly what was
checked: a key that appears twice, or in another letter case, cannot mean one thing here and another thing there.
"""
import json
import os
import re
import threading
from collections import deque
from dataclasses import dataclass
from typing import Any, Literal

KEYS = {"jsonrpc", "id", "method", "params", "result", "error"}
HEAD, TAIL = 4096, 512          # what is kept of a line that is too long, to find out which request it belongs to
CHUNK = 65536

PARSE_ERROR, INVALID_REQUEST, INVALID_PARAMS, INTERNAL_ERROR, REFUSED = -32700, -32600, -32602, -32603, -32001

IdKey = tuple[str, str | int]
Kind = Literal["request", "notification", "response"]


class Malformed(ValueError):
    """A line that is not one valid message. `code` is stable; `waiting` lists the requests it names.

    `answers`: it could be meant as the answer to them. A broken question must not end somebody else's request.
    """

    def __init__(self, code: str, *waiting: str | int | None, answers: bool = True):
        super().__init__(code)
        self.code, self.answers = code, answers
        self.waiting = [request_id for request_id in waiting if id_key(request_id)]


@dataclass(frozen=True)
class Message:
    kind: Kind
    body: dict[str, Any]
    size: int = 0               # bytes on the line it came from

    @property
    def id(self) -> str | int | None:
        return self.body.get("id")

    @property
    def key(self) -> IdKey | None:
        return id_key(self.body.get("id"))

    @property
    def method(self) -> str:
        return self.body.get("method", "")

    @property
    def params(self) -> dict[str, Any]:
        return self.body.get("params") or {}


def id_key(value: object) -> IdKey | None:
    """1 and "1" are different requests; true and 1.0 are not usable ids, although Python treats them as 1."""
    return ("text", value) if isinstance(value, str) else ("number", value) if isinstance(value, int) and not isinstance(value, bool) else None


# ---------------------------------------------------------------- parsing and writing

def parse(line: bytes) -> Message | None:
    """One message, None for a blank line, or Malformed. Batches are refused: a call could hide inside one."""
    try:
        text = line.decode("utf-8")
    except UnicodeDecodeError:
        raise Malformed("INVALID_UTF8", find_id(line[:HEAD], line[-TAIL:])) from None
    if not text.strip():
        return None
    try:
        body = json.loads(text, parse_constant=_no_constant, parse_float=_finite)
    except (ValueError, RecursionError):
        raise Malformed("INVALID_JSON", find_id(line[:HEAD], line[-TAIL:])) from None
    if isinstance(body, list):
        raise Malformed("BATCH_NOT_SUPPORTED", *(item.get("id") for item in body[:1000] if isinstance(item, dict) and "method" in item))
    if not isinstance(body, dict):
        raise Malformed("NOT_A_MESSAGE")
    known = body.get("id")
    if set(body) - KEYS or body.get("jsonrpc") != "2.0" or ("id" in body and id_key(known) is None and "error" not in body):
        raise Malformed("NOT_A_MESSAGE", known, answers="method" not in body)
    if body.get("params", {}) is None:
        del body["params"]
    answer = [key for key in ("result", "error") if key in body]
    if "method" in body:
        if answer or not isinstance(body["method"], str) or not isinstance(body.get("params", {}), dict):
            raise Malformed("NOT_A_MESSAGE", known, answers=False)
        return Message("request" if "id" in body else "notification", body, len(line))
    if len(answer) != 1 or "params" in body or "id" not in body or not isinstance(body[answer[0]], dict):
        raise Malformed("NOT_A_MESSAGE", known)
    return Message("response", body, len(line))


def _no_constant(name: str):
    raise ValueError(f"{name} is not JSON")


def _finite(text: str) -> float:
    value = float(text)
    if value in (float("inf"), float("-inf")):
        raise ValueError(f"{text} is too large")        # Python would write it back as Infinity, which is not JSON
    return value


def dump(body: dict[str, Any]) -> bytes:
    """One line of JSON, never with a line break inside."""
    try:
        return json.dumps(body, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8") + b"\n"
    except UnicodeEncodeError:              # half of a surrogate pair; written as an escape it stays valid JSON
        return json.dumps(body, separators=(",", ":"), allow_nan=False).encode("ascii") + b"\n"


def error(request_id: str | int | None, code: int, message: str, data: dict | None = None) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message, **({"data": data} if data else {})}}


_TAIL_ID = re.compile(r',\s*"id"\s*:\s*("(?:[^"\\]|\\.)*"|-?\d{1,18})\s*(?:,\s*"jsonrpc"\s*:\s*"2\.0"\s*)?\}\s*$')


def find_id(head: bytes, tail: bytes) -> str | int | None:
    """The request a line belongs to when it cannot be parsed or was not kept. Good enough to answer, never to run it."""
    text = head.decode("utf-8", "replace")
    decoder, at = json.JSONDecoder(), len(text) - len(text.lstrip())
    try:
        while at < len(text) and text[at] in "{,":
            key, at = decoder.raw_decode(text, _skip(text, at + 1))
            at = _skip(text, at)
            if text[at] != ":":
                break
            value, at = decoder.raw_decode(text, _skip(text, at + 1))
            if key == "id":
                return value if id_key(value) else None
            at = _skip(text, at)
    except (ValueError, IndexError, RecursionError):
        pass
    found = _TAIL_ID.search(tail.decode("utf-8", "replace"))
    try:
        return json.loads(found[1]) if found else None
    except ValueError:
        return None


def _skip(text: str, at: int) -> int:
    while text[at] in " \t\r\n":
        at += 1
    return at


# ---------------------------------------------------------------- reading lines

@dataclass(frozen=True)
class TooLong:
    size: int
    head: bytes
    tail: bytes


class LineReader:
    """Lines of at most `limit` bytes. The rest of a longer line is skipped without being kept in memory.

    With a file descriptor it reads the descriptor itself: a thread that waits inside a buffered Python stream holds
    that stream's lock, so nobody could close the stream and the interpreter could not shut down cleanly.
    """

    def __init__(self, source: Any, limit: int):
        self.limit = limit
        self._buffer = bytearray()
        self._ended = self._stopped = False
        if isinstance(source, int):
            self._more = lambda: os.read(source, CHUNK)
        else:
            stream = getattr(source, "buffer", source)
            self._more = lambda: _bytes(stream.readline(CHUNK))

    def __iter__(self):
        while not self._stopped and (line := self.read()) is not None:
            yield line

    def stop(self) -> None:
        """Read nothing more. A read that is waiting already ends with the next data and drops it."""
        self._stopped = True

    def read(self) -> bytes | TooLong | None:
        """The next line without its line break, or None at the end. A last line without a break counts too."""
        size, head, tail, searched = 0, b"", b"", 0
        while True:
            end = self._buffer.find(b"\n", searched)
            if end < 0 and not self._ended and len(self._buffer) <= self.limit:
                searched = len(self._buffer)
                try:
                    chunk = self._more()
                except (OSError, ValueError):       # closed underneath us: the same as the end
                    chunk = b""
                self._ended = not chunk
                self._buffer += chunk
                continue
            if end < 0 and not self._buffer and not size:
                return None
            complete = end >= 0 or self._ended
            part = bytes(self._buffer[:end if end >= 0 else len(self._buffer)])
            del self._buffer[:len(part) + (1 if end >= 0 else 0)]
            if complete and not size and len(part) <= self.limit:
                return part
            head = head or part[:HEAD]
            tail = (tail + part)[-TAIL:]
            size += len(part)
            searched = 0
            if complete:
                return TooLong(size, head, tail)


def _bytes(data: str | bytes | None) -> bytes:
    return data.encode("utf-8", "surrogatepass") if isinstance(data, str) else data or b""


# ---------------------------------------------------------------- writing

class Output:
    """Queue and thread in front of a pipe, so a reader that is slow or gone never blocks the traffic behind it.

    `limit` bounds what may wait. Beyond it put() blocks, because the other side has stopped reading altogether.
    """

    def __init__(self, target: Any, name: str, limit: int = 64_000_000):
        self._write = self._descriptor(target) if isinstance(target, int) else self._stream(target)
        self._limit = limit
        self._waiting: deque[bytes] = deque()
        self._size = 0
        self._busy = self._closed = False
        self._change = threading.Condition()
        self.broken = threading.Event()
        self._thread = threading.Thread(target=self._run, name=name, daemon=True)
        self._thread.start()

    @staticmethod
    def _descriptor(target: int):
        def write(data: bytes) -> None:
            view = memoryview(data)
            while view:
                view = view[os.write(target, view):]
        return write

    @staticmethod
    def _stream(target: Any):
        binary = getattr(target, "buffer", None)

        def write(data: bytes) -> None:
            if binary is not None:
                binary.write(data)
            else:
                try:
                    target.write(data.decode("utf-8"))
                except TypeError:
                    target.write(data)
            target.flush()
        return write

    def put(self, data: bytes) -> None:
        with self._change:
            self._change.wait_for(lambda: self._size < self._limit or self.broken.is_set() or self._closed)
            if self.broken.is_set() or self._closed:
                return
            self._waiting.append(data)
            self._size += len(data)
            self._change.notify_all()

    def offer(self, data: bytes) -> bool:
        """Like put(), but gives up instead of waiting. For text that may be lost."""
        with self._change:
            if self.broken.is_set() or self._closed or self._size >= self._limit:
                return False
            self._waiting.append(data)
            self._size += len(data)
            self._change.notify_all()
            return True

    def drain(self, timeout: float) -> bool:
        """Wait until everything was written. False when the other side does not read any more."""
        with self._change:
            return self._change.wait_for(lambda: self.broken.is_set() or not (self._waiting or self._busy), timeout) and not self.broken.is_set()

    def close(self, timeout: float) -> bool:
        """Write what is left, then end the thread. What a stuck reader does not take within `timeout` is given up."""
        written = self.drain(timeout)
        with self._change:
            self._closed = True
            self._waiting.clear()
            self._change.notify_all()
        return written

    def _run(self) -> None:
        while True:
            with self._change:
                self._busy = False
                self._change.notify_all()
                self._change.wait_for(lambda: self._waiting or self._closed)
                if not self._waiting:
                    return
                data = b"".join(self._waiting)
                self._waiting.clear()
                self._busy = True
            try:
                self._write(data)
            except (OSError, ValueError):
                self.broken.set()
            with self._change:
                self._size -= len(data)
                if self.broken.is_set():
                    self._waiting.clear()
                    self._busy = False
                    self._change.notify_all()
                    return
