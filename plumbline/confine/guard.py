"""Runs inside the lock, before the server: says what the server tries to reach outside its limits, then starts it.

This is the messenger, not the lock. Code that wants to can silence it; the sandbox of the operating system still
refuses. It uses nothing but Python's own library, because it runs where Plumbline cannot be read.

guard.py script PATH ARGUMENTS... | guard.py module NAME ARGUMENTS...
"""
import json
import os
import runpy
import sys

WRITES = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
READS = {"os.listdir", "os.scandir", "os.walk", "os.fwalk", "glob.glob"}
CHANGES = {"os.remove", "os.rename", "os.rmdir", "os.mkdir", "os.chmod", "os.chown", "os.link", "os.symlink", "os.truncate", "os.utime", "shutil.rmtree", "shutil.move", "shutil.copyfile", "shutil.copytree"}
RUNS = {"subprocess.Popen", "os.system", "os.exec", "os.posix_spawn", "os.spawn", "os.startfile", "os.fork", "os.forkpty", "pty.spawn"}
SENDS = {"socket.connect", "socket.getaddrinfo", "socket.gethostbyname", "socket.sendto", "socket.sendmsg", "socket.bind"}


def watch(places, tell):
    folders, files, look = (tuple(places[name]) for name in ("folders", "files", "look"))
    fsdecode, realpath, dump, write = os.fsdecode, os.path.realpath, json.dumps, os.write
    busy = []

    def outside(target, listing):
        place = realpath(target)
        return not (place in files or place in folders or any(place.startswith(folder.rstrip("/") + "/") for folder in folders) or listing and place in look)

    def refuse(kind, target):
        try:
            write(tell, (dump({"kind": kind, "target": str(target)[:500]}) + "\n").encode("ascii"))
        except OSError:
            pass
        raise PermissionError(1, "Outside the limits that were approved for this tool", str(target)[:500])

    def hook(event, values):
        if busy:
            return
        busy.append(1)
        found = None
        try:
            if event == "open":
                target, _, flags = values
                if isinstance(target, (str, bytes)) or hasattr(target, "__fspath__"):
                    name = fsdecode(target)
                    if (flags or 0) & WRITES and name != "/dev/null":
                        found = "write", name
                    elif not name.endswith((".pyc", ".pyo")) and outside(name, False):
                        found = "read", name
            elif event == "sqlite3.connect":    # it opens files without telling Python
                if isinstance(values[0], (str, bytes)) and fsdecode(values[0]) not in ("", ":memory:"):
                    found = "write", fsdecode(values[0])
            elif event in READS:
                if isinstance(values[0], (str, bytes)) and event != "glob.glob" and outside(fsdecode(values[0]), True):
                    found = "read", fsdecode(values[0])
            elif event in CHANGES:
                found = "write", fsdecode(values[0]) if isinstance(values[0], (str, bytes)) else "a file"
            elif event in RUNS:
                found = "run", values[1] if event == "subprocess.Popen" else values[0] if values else "a second process"
            elif event in SENDS:
                found = "send", values[0] if event in ("socket.getaddrinfo", "socket.gethostbyname") else values[1]
        finally:
            busy.pop()
        if found:
            refuse(*found)

    sys.addaudithook(hook)


def main():
    settings = json.loads(os.environ.pop("PLUMBLINE_LIMITS"))
    kind, name, rest = sys.argv[1], sys.argv[2], sys.argv[3:]
    sys.dont_write_bytecode = True
    del sys.path[0]                     # the folder of this file
    for module in ("encodings.idna", "asyncio", "mimetypes"):
        __import__(module)              # their own first steps are none of the server's doing
    watch(settings["places"], settings["tell"])
    sys.argv = [name, *rest]
    if kind == "module":
        sys.path.insert(0, os.getcwd())
        runpy.run_module(name, run_name="__main__", alter_sys=True)
    else:
        sys.path.insert(0, os.path.dirname(os.path.realpath(name)))
        runpy.run_path(name, run_name="__main__")


if __name__ == "__main__":
    main()
