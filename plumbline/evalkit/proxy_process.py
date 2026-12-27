"""The proxy as a process of its own, for the latency benchmark. It measures its own memory when it ends.

    python -m plumbline.evalkit.proxy_process CONFIG.json

Standard input and output carry the protocol, as with `plumbline run`. The server is scanned and approved here first, so
that the same code works with a store in memory, which no other process could fill.
"""
import json
import os
import sys
from pathlib import Path

from plumbline.common.schemas import PolicyConfig
from plumbline.evalkit.parts import open_store, text_scorer
from plumbline.evalkit.results import write_json


def peak_memory() -> int | None:
    """Largest resident size of this process so far, in bytes. None where the system does not tell."""
    try:
        import resource
    except ImportError:
        return _peak_on_windows()
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return peak if sys.platform == "darwin" else peak * 1024        # macOS reports bytes, Linux kibibytes


def _peak_on_windows() -> int | None:
    try:
        import ctypes
        from ctypes import wintypes

        class Counters(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("faults", wintypes.DWORD)] + [(name, ctypes.c_size_t) for name in (
                "peak", "current", "peak_paged", "paged", "peak_nonpaged", "nonpaged", "pagefile", "peak_pagefile")]

        counters = Counters(cb=ctypes.sizeof(Counters))
        found = ctypes.windll.kernel32.K32GetProcessMemoryInfo(ctypes.windll.kernel32.GetCurrentProcess(), ctypes.byref(counters), counters.cb)
        return counters.peak if found else None
    except (ImportError, AttributeError, OSError):
        return None


def main(config_file: str) -> int:
    from plumbline.proxy.stdio import run_stdio
    from plumbline.service import PlumblineService

    config = json.loads(Path(config_file).read_text(encoding="utf-8"))
    store = open_store(config["store"], Path(config["folder"]))
    service = PlumblineService(store, text_scorer=text_scorer())
    record, _, profile = service.register(config["server"], config["server_id"])
    service.approve_version(config["server_id"], record.version_id, [*(tool.name for tool in profile.tools), "*"], by="benchmark")
    before = peak_memory()
    code = run_stdio(config["command"], config["server_id"], store, sys.stdin, sys.stdout, source=config["server"], policy=PolicyConfig(**config["policy"]),
                     text_scorer=text_scorer(), service=service)
    write_json(Path(config["report"]), {"exit_code": code, "peak_memory_bytes": peak_memory(), "memory_before_the_first_call_bytes": before, "events": store.count_events(), "process": os.getpid()})
    store.close()
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
