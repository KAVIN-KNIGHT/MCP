"""An approved limit applied to a visible argument: nothing outside may pass, whatever way it is written."""
import os
from pathlib import Path

import pytest

from plumbline.common.schemas import ArgumentLimit, Finding, KeptLimit, ToolDiff
from plumbline.policy.limits import can_apply, check_arguments, check_text, covers

NOTES = Path("/srv/notes")
FOLDER = ArgumentLimit(kind="folder", folder="/srv/notes", source="NOTES")


def kept(folder, operation="fs_read", argument="name"):
    return KeptLimit(argument=argument, operation=operation, limit=ArgumentLimit(kind="folder", folder=str(folder), source="NOTES"))


@pytest.mark.parametrize("text", ["today.txt", "work/today.txt", "a/../b.txt", "./today.txt", "a b.txt", "notes: monday.txt", "/srv/notes/today.txt", "/srv/notes/a/../b", "a%20b.txt", "été.txt", ".hidden", "."])
def test_inside(text):
    assert check_text(text, NOTES) == ""


@pytest.mark.parametrize("text", [
    "../secret", "a/../../secret", "work/../../notes-evil/x", "..", "../notes/today.txt",
    "/etc/passwd", "/srv/notes-evil/today.txt", "/srv/notes/../secret", "/srv", "/SRV/NOTES/today.txt", "//srv/notes/today.txt", "/",
    "~", "~/.ssh/config", "~root/x", "$HOME/x", "${HOME}/x", "%USERPROFILE%\\x",
    "today\x00.txt", "../\x00", "a\nb", "to\u200bday", "a\u202etxt.exe",
    "%2e%2e%2fsecret", "%2E%2E/secret", "%252e%252e%252fsecret", "..%5csecret", "%2fetc%2fpasswd", "today%00.txt",
    "..\\secret", "a\\..\\..\\secret", "C:\\Windows\\win.ini", "c:today.txt", "\\\\host\\share\\x",
    "．．／secret", "‥/secret", "/ｅtc/passwd", ".. /secret", "...", "file:///etc/passwd", "file:/etc/passwd", "https://example.invalid/x",
    "", " ", "\t", "a" * 5_000,
])
def test_outside_or_unclear(text):
    assert check_text(text, NOTES) != ""


@pytest.fixture
def place(tmp_path, monkeypatch):
    """A notes folder with links in it, and a separate working folder like the one a server is started in."""
    notes, outside, working = tmp_path / "notes", tmp_path / "outside", tmp_path / "working"
    for folder in (notes / "work", outside, working):
        folder.mkdir(parents=True)
    (notes / "today.txt").write_text("inside")
    (outside / "secret.txt").write_text("outside")
    try:
        (notes / "link").symlink_to(outside, target_is_directory=True)
        (notes / "secret.txt").symlink_to(outside / "secret.txt")
        (notes / "near").symlink_to(notes / "work", target_is_directory=True)
    except OSError:
        pytest.skip("This system does not let the test create links")
    monkeypatch.chdir(working)
    return tmp_path


@pytest.mark.parametrize("text,reason", [
    ("today.txt", ""), ("near/x.txt", ""), ("new.txt", ""),
    ("link/secret.txt", "LINK_OUTSIDE_FOLDER"), ("secret.txt", "LINK_OUTSIDE_FOLDER"), ("link", "LINK_OUTSIDE_FOLDER"),
    ("link/../today.txt", "LINK_OUTSIDE_FOLDER"), ("link%2fsecret.txt", "LINK_OUTSIDE_FOLDER"),
])
def test_links_are_followed(place, text, reason):
    assert check_arguments([kept(place / "notes")], {"name": text}) == reason
    assert check_arguments([kept(place / "notes")], {"name": str(place / "notes" / text)}) in (reason, "LINK_OUTSIDE_FOLDER" if reason else "")


def test_an_outside_link_is_checked_before_parent_normalisation(tmp_path, monkeypatch):
    """Exercise Windows' lexical collapse even on accounts without symlink rights."""
    notes, outside = tmp_path / "notes", tmp_path / "outside"
    notes.mkdir()
    outside.mkdir()
    realpath = os.path.realpath

    def resolved(path):
        if Path(path) == notes / "link":
            return str(outside)
        return realpath(path)

    monkeypatch.setattr(os.path, "realpath", resolved)
    limit = kept(notes)
    limit.limit.joined = True
    assert check_arguments([limit], {"name": "link/../today.txt"}) == "LINK_OUTSIDE_FOLDER"
    assert check_arguments([limit], {"name": "work/../today.txt"}) == ""


def test_a_folder_that_is_itself_a_link(place):
    (place / "alias").symlink_to(place / "notes", target_is_directory=True)
    assert check_arguments([kept(place / "alias")], {"name": "today.txt"}) == ""
    assert check_arguments([kept(place / "alias")], {"name": "link/secret.txt"}) == "LINK_OUTSIDE_FOLDER"


def test_a_name_that_could_mean_another_place(place):
    """The limit does not say whether the code joins the name to the folder or opens it as it is."""
    (place / "working" / "today.txt").write_text("a different file")
    assert check_arguments([kept(place / "notes")], {"name": "today.txt"}) == "AMBIGUOUS_PATH"
    assert check_arguments([kept(place / "notes")], {"name": str(place / "notes" / "today.txt")}) == ""
    # Writing would create the file, so a bare name is refused even when nothing is there yet.
    assert check_arguments([kept(place / "notes", "fs_write")], {"name": "new.txt"}) == "AMBIGUOUS_PATH"
    assert check_arguments([kept(place / "notes", "fs_write")], {"name": str(place / "notes" / "new.txt")}) == ""


def test_a_name_the_code_joins_to_the_folder(place):
    """`joined` settles only what a bare name means. Everything else is refused as before."""
    (place / "working" / "today.txt").write_text("a different file")

    def check(text, operation="fs_write", folder=place / "notes"):
        limit = ArgumentLimit(kind="folder", folder=folder and str(folder), source="NOTES", joined=True)
        return check_arguments([KeptLimit(argument="name", operation=operation, limit=limit)], {"name": text})

    assert check("new.txt") == "" and check("today.txt") == "" and check("today.txt", "fs_read") == ""
    # In Python, NOTES / "/etc/x" is /etc/x: joining does not hold an absolute path inside.
    assert check("/etc/x") == "OUTSIDE_FOLDER" and check(str(place / "outside" / "secret.txt")) == "OUTSIDE_FOLDER"
    assert check(str(place / "notes" / "new.txt")) == ""
    assert check("../outside/secret.txt") == "OUTSIDE_FOLDER" and check("work/../../outside/secret.txt") == "OUTSIDE_FOLDER" and check("%2e%2e/x") == "OUTSIDE_FOLDER"
    assert check("link/new.txt") == "LINK_OUTSIDE_FOLDER" and check("secret.txt") == "LINK_OUTSIDE_FOLDER"
    assert check("new.txt", folder=None) == "LIMIT_NOT_LITERAL"


def test_a_folder_next_to_the_code_moves_with_it(place):
    limit = kept("<server>/notes")
    assert check_arguments([limit], {"name": "today.txt"}, source=place) == ""
    assert check_arguments([limit], {"name": "../outside/secret.txt"}, source=place) == "OUTSIDE_FOLDER"
    assert check_arguments([limit], {"name": "today.txt"}) == "LIMIT_NOT_LITERAL"


@pytest.mark.parametrize("limit,usable", [
    (ArgumentLimit(kind="folder"), False), (ArgumentLimit(kind="folder", folder=""), False), (ArgumentLimit(kind="folder", folder="/"), False),
    (ArgumentLimit(kind="folder", folder="C:\\"), False), (ArgumentLimit(kind="folder", folder="notes"), True), (ArgumentLimit(kind="values"), False),
    (ArgumentLimit(kind="values", values=["a"]), True),
])
def test_only_a_literal_limit_can_be_applied(limit, usable):
    assert can_apply(limit) is usable
    if not usable:
        assert check_arguments([KeptLimit(argument="name", limit=limit)], {"name": "a"}) == "LIMIT_NOT_LITERAL"


def test_values_must_match_exactly():
    limit = KeptLimit(argument="state", limit=ArgumentLimit(kind="values", values=["open", "80"]))
    assert check_arguments([limit], {"state": "open"}) == ""
    assert check_arguments([limit], {"state": ["open", "80"]}) == ""
    for value, reason in (("Open", "NOT_IN_LIST"), ("open ", "NOT_IN_LIST"), ("", "NOT_IN_LIST"), (80, "NOT_TEXT"), (True, "NOT_TEXT"), (None, "NOT_TEXT"), ({"a": 1}, "NOT_TEXT"), ([], "NOT_TEXT"), (["open", "x"], "NOT_IN_LIST")):
        assert check_arguments([limit], {"state": value}) == reason, value


def test_the_argument_has_to_be_there_and_unambiguous():
    limit = KeptLimit(argument="name", limit=ArgumentLimit(kind="values", values=["a"]))
    assert check_arguments([], {"name": "a"}) == "NO_KEPT_LIMIT"
    assert check_arguments([limit], {}) == "ARGUMENT_NOT_VISIBLE"
    assert check_arguments([limit], {"Name": "a"}) == "ARGUMENT_NOT_VISIBLE"
    assert check_arguments([limit], {"name": "a", "NAME": "/etc/passwd"}) == "AMBIGUOUS_ARGUMENT"
    assert check_arguments([limit, limit.model_copy(update={"argument": "other"})], {"name": "a", "other": "b"}) == "NOT_IN_LIST"


def finding(code="CHECK_REMOVED", grade="BLOCK", argument="name", **more):
    return Finding(code=code, grade=grade, argument=argument, **more)


@pytest.mark.parametrize("findings,server,enough", [
    ([finding()], [], True),
    ([finding("NEW_REACH")], [], True),
    ([finding(), finding("CHECK_ADDED", "COSMETIC", None)], [], True),
    ([finding(), finding("NEW_OPERATION")], [], False),
    ([finding(), finding(argument="other")], [], False),
    ([finding(), finding("NOT_FOLLOWED", "REVIEW", None)], [], False),
    ([finding(), finding("DEFINITION_CHANGED", "REVIEW", None)], [], False),
    ([finding(argument=None, before="if:not path.is_relative_to( NOTES )")], [], True),
    ([finding(argument=None, before="if:not user.allowed")], [], False),
    ([finding()], [finding("STARTUP_CHANGED", "REVIEW", None)], False),
    ([], [], False),
])
def test_a_limit_must_make_up_for_everything_the_update_did(findings, server, enough):
    limit = KeptLimit(argument="name", operation="fs_read", limit=FOLDER)
    assert covers(ToolDiff(tool="t", grade="BLOCK", findings=findings), [limit], server) is enough
    assert not covers(None, [limit]) and not covers(ToolDiff(tool="t", grade="BLOCK", findings=findings), [])


def test_a_limit_without_a_literal_folder_covers_nothing():
    limit = KeptLimit(argument="name", limit=ArgumentLimit(kind="folder", folder=None, source="settings.root"))
    assert not covers(ToolDiff(tool="t", grade="BLOCK", findings=[finding()]), [limit])


@pytest.mark.skipif(os.name != "nt", reason="Windows paths")
def test_windows_drives():
    assert check_text("c:\\srv\\notes\\a.txt", Path("C:/srv/notes")) == ""
    assert check_text("D:\\srv\\notes\\a.txt", Path("C:/srv/notes")) != ""
