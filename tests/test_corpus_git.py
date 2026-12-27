"""Reading a commit from a clone that is not trusted. The clones are made here; nothing is fetched."""
import os
import shutil
import subprocess
import zlib
from pathlib import Path

import pytest

from plumbline.corpus import gitread
from plumbline.corpus.gitread import GitReadError, commit_files

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")


def git(folder: Path, *arguments: str) -> str:
    environment = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    environment |= {f"GIT_{role}_{field}": value for role in ("AUTHOR", "COMMITTER") for field, value in (("NAME", "Test"), ("EMAIL", "test@example.invalid"))}
    return subprocess.run(["git", "-c", "core.autocrlf=false", *arguments], cwd=folder, env=environment, check=True, capture_output=True, text=True).stdout.strip()


def commit(folder: Path, files: dict[str, str]) -> str:
    for name, text in files.items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(text, encoding="utf-8", newline="\n")
    git(folder, "add", "--all")
    git(folder, "commit", "--quiet", "--message", "test")
    return git(folder, "rev-parse", "HEAD")


@pytest.fixture
def clone(tmp_path):
    folder = tmp_path / "clone"
    folder.mkdir()
    git(folder, "init", "--quiet")
    first = commit(folder, {"src/server.py": "x = 1\n", "tests/test_server.py": "import pytest\n", "docs/conf.py": "", "README.md": "text", "pyproject.toml": "[project]\n"})
    second = commit(folder, {"src/server.py": "x = 2\n", "src/helper.py": ""})
    return folder, first, second


def object_file(folder: Path, commit_id: str, path: str) -> Path:
    name = git(folder, "rev-parse", f"{commit_id}:{path}")
    return folder / ".git" / "objects" / name[:2] / name[2:]


def test_every_commit_is_read_without_a_checkout(clone):
    folder, first, second = clone
    (folder / "src" / "server.py").write_text("x = 'changed on disk'\n", encoding="utf-8")
    assert commit_files(folder, first) == {"pyproject.toml": "[project]\n", "src/server.py": "x = 1\n"}
    assert commit_files(folder, second) == {"pyproject.toml": "[project]\n", "src/helper.py": "", "src/server.py": "x = 2\n"}


@pytest.mark.parametrize("name", ["HEAD", "main", "abc123", "--batch-command", "../" + "a" * 37, "A" * 40])
def test_only_full_commit_ids_are_accepted(clone, name):
    with pytest.raises(GitReadError, match="full commit id"):
        commit_files(clone[0], name)


def test_an_unknown_commit_and_a_folder_that_is_no_clone_are_errors(clone, tmp_path):
    folder, first, _ = clone
    with pytest.raises(GitReadError, match="not in the local clone"):
        commit_files(folder, "0" * 40)
    with pytest.raises(GitReadError, match="own .git folder"):         # Git itself would use the clone above
        commit_files(folder / "src", first)


def make_partial_and_hostile(folder: Path, first: str, marker: Path, missing: str) -> None:
    """The clone lacks one object, and its own config says to get it by running a program."""
    os.chmod(object_file(folder, first, missing), 0o600)
    object_file(folder, first, missing).unlink()
    program = f"ext::sh -c touch% {marker.as_posix()}"
    for key, value in {"extensions.partialClone": "origin", "remote.origin.promisor": "true", "remote.origin.url": program, "protocol.ext.allow": "always",
                       "core.fsmonitor": f"touch {marker.as_posix()}", "core.pager": f"touch {marker.as_posix()}"}.items():
        git(folder, "config", key, value)


def test_a_missing_object_is_an_error_and_starts_no_program(clone, tmp_path):
    folder, first, second = clone
    marker = tmp_path / "program-ran"
    make_partial_and_hostile(folder, first, marker, "src/server.py")
    with pytest.raises(GitReadError, match="1 blob objects are not in the local clone"):
        commit_files(folder, first)
    with pytest.raises(GitReadError):
        commit_files(folder, first, mark_missing=True)                 # code is never replaced by a mark
    assert commit_files(folder, second)["src/server.py"] == "x = 2\n"
    assert not marker.exists()


@pytest.mark.skipif(os.name == "nt", reason="needs a POSIX shell")
def test_without_the_two_variables_the_same_clone_does_start_a_program(clone, tmp_path, monkeypatch):
    # Shows that the test above can fail: protocol.allow=never is not enough on its own.
    folder, first, _ = clone
    marker = tmp_path / "program-ran"
    make_partial_and_hostile(folder, first, marker, "src/server.py")
    monkeypatch.setattr(gitread, "CLOSED", {key: value for key, value in gitread.CLOSED.items() if key not in ("GIT_ALLOW_PROTOCOL", "GIT_NO_LAZY_FETCH")})
    with pytest.raises(GitReadError):
        commit_files(folder, first)
    assert marker.exists()


def test_a_missing_dependency_file_can_be_marked(clone, tmp_path):
    folder, first, _ = clone
    name = git(folder, "rev-parse", f"{first}:pyproject.toml")
    make_partial_and_hostile(folder, first, tmp_path / "program-ran", "pyproject.toml")
    with pytest.raises(GitReadError):
        commit_files(folder, first)
    files = commit_files(folder, first, mark_missing=True)
    assert name in files["pyproject.toml"] and files["src/server.py"] == "x = 1\n"
    assert not (tmp_path / "program-ran").exists()


def test_an_object_that_does_not_match_its_id_is_refused(clone):
    folder, first, _ = clone
    path = object_file(folder, first, "src/server.py")
    os.chmod(path, 0o600)
    path.write_bytes(zlib.compress(b"blob 6\0x = 9\n"))
    with pytest.raises(GitReadError, match="does not match its id"):          # Git itself hands it out without a word
        commit_files(folder, first)


def test_a_replaced_object_is_not_followed(clone):
    folder, first, second = clone
    git(folder, "replace", git(folder, "rev-parse", f"{first}:src/server.py"), git(folder, "rev-parse", f"{second}:src/server.py"))
    assert commit_files(folder, first)["src/server.py"] == "x = 1\n"


@pytest.mark.skipif(os.name == "nt", reason="links need extra rights on Windows")
def test_a_linked_source_file_is_refused(clone):
    folder, _, _ = clone
    (folder / "src" / "other.py").symlink_to("/etc/hosts")
    git(folder, "add", "--all")
    git(folder, "commit", "--quiet", "--message", "link")
    with pytest.raises(GitReadError, match="link"):
        commit_files(folder, git(folder, "rev-parse", "HEAD"))


def test_large_objects_are_refused(clone, monkeypatch):
    folder, first, _ = clone
    monkeypatch.setattr(gitread, "MAX_FILE", 5)
    with pytest.raises(GitReadError, match="larger than allowed"):
        commit_files(folder, first)
