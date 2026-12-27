"""Which files count as a server's code. A file that can run and does not count could change without a question."""
import importlib._bootstrap_external as cache
import os
import sys

import pytest

from plumbline.common.hashing import files_hash, source_files, source_hash, unread_files

links = pytest.mark.skipif(sys.platform == "win32", reason="Links need extra rights on Windows")


@pytest.fixture
def server(tmp_path):
    folder = tmp_path / "server"
    (folder / "pkg").mkdir(parents=True)
    (folder / "server.py").write_text("import pkg\n", encoding="utf-8", newline="\n")
    (folder / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (folder / "requirements.txt").write_text("mcp\n", encoding="utf-8", newline="\n")
    (folder / "notes.txt").write_text("data", encoding="utf-8")
    return folder


def put(path, data=b"x"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def compiled(checked):
    return cache._code_to_hash_pyc(compile("", "x", "exec"), b"\0" * 8, checked=checked)


def test_a_server_of_plain_text_has_the_same_digest_in_memory_and_on_disk(server):
    files = {path.relative_to(server).as_posix(): path.read_text(encoding="utf-8") for path in source_files(server)}
    assert sorted(files) == ["pkg/__init__.py", "requirements.txt", "server.py"] and unread_files(server) == {}
    assert source_hash(server) == files_hash(files)


@pytest.mark.parametrize("name, data", [
    ("speedups.pyc", b"x"), ("pkg/fast.cpython-313-darwin.so", b"x"), ("pkg/fast.pyd", b"x"), ("start.pth", b"import os"), ("tool.pyw", b"x"),
    ("vendor.zip", b"PK"), ("setup.sh", b"echo"), ("RUN.BAT", b"x"), ("bin/helper", b"#!/bin/sh\n"), ("bin/native", b"\x7fELF.."),
    ("venv/payload.py", b"x"), ("venv/__init__.py", b"x"), ("__pycache__/server.cpython-313.pyc", None), ("pkg/__pycache__/deep/a.pyc", None)])
def test_files_that_can_run_count_even_when_they_cannot_be_read(server, name, data):
    before = source_hash(server)
    put(server / name, compiled(False) if data is None else data)
    added = source_hash(server)
    assert added != before and list(unread_files(server)) == [name] and server / name not in source_files(server)
    if data is not None:
        put(server / name, data + b"y")
        assert source_hash(server) not in (before, added)


@pytest.mark.parametrize("name, data", [
    ("notes2.txt", b"x"), ("page.js", b"x"), ("LICENSE", b"MIT"), ("empty", b""), (".git/hooks/pre-commit", b"#!/bin/sh"), (".plumbline/state.sqlite3", b"x"),
    ("node_modules/a/run.sh", b"x"), ("__pycache__/server.cpython-313.pyc", None), ("__pycache__/readme.txt", b"x")])
def test_what_does_not_count(server, name, data):
    before = source_hash(server)
    put(server / name, compiled(True) if data is None else data)
    assert source_hash(server) == before and unread_files(server) == {}


def test_a_virtual_environment_is_known_by_its_settings_file_and_not_by_its_name(server):
    before = source_hash(server)
    put(server / ".venv/pyvenv.cfg")
    put(server / ".venv/lib/site.py")
    assert source_hash(server) == before
    put(server / ".venv/__init__.py")                    # importable, so it is a package
    assert set(unread_files(server)) == {".venv/__init__.py", ".venv/lib/site.py"}


@links
def test_links_count_with_what_stands_behind_them(server, tmp_path):
    before = source_hash(server)
    os.symlink(server / "notes.txt", server / "colorsys.py")
    linked = source_hash(server)
    (server / "notes.txt").write_text("other", encoding="utf-8")
    assert len({before, linked, source_hash(server)}) == 3 and list(unread_files(server)) == ["colorsys.py"]

    outside = tmp_path / "outside"
    put(outside / "__init__.py", b"a")
    os.symlink(outside, server / "speedups")
    first = source_hash(server)
    put(outside / "__init__.py", b"b")
    assert source_hash(server) != first
    os.symlink(server, outside / "loop")                 # ends, although the folders contain each other
    os.symlink(tmp_path / "nowhere", server / "broken")
    assert source_hash(server) == source_hash(server) and "broken" in unread_files(server)
