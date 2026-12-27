"""Archives are read in memory, completely or not at all. No network."""
import gzip
import hashlib
import io
import json
import tarfile
import zipfile

import pytest

from plumbline.corpus import archives
from plumbline.corpus.archives import ArchiveError, package_files, read_archive

METADATA = "Metadata-Version: 2.4\nName: demo\nVersion: 1.0\nRequires-Dist: mcp>=1.2\nRequires-Dist: httpx>=0.27\nRequires-Dist: pytest; extra == \"dev\"\n\nText"


def wheel(files: dict[str, str | bytes], links: dict[str, str] | None = None) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, text in files.items():
            archive.writestr(name, text)
        for name, target in (links or {}).items():
            info = zipfile.ZipInfo(name)
            info.create_system, info.external_attr = 3, 0o120777 << 16
            archive.writestr(info, target)
    return buffer.getvalue()


def source_release(files: dict[str, str], links: dict[str, str] | None = None) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, text in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(text.encode())
            archive.addfile(info, io.BytesIO(text.encode()))
        for name, target in (links or {}).items():
            info = tarfile.TarInfo(name)
            info.type, info.linkname = tarfile.SYMTYPE, target
            archive.addfile(info)
    return buffer.getvalue()


def test_a_wheel_is_read_without_tests_docs_and_data():
    files = read_archive(wheel({
        "demo/server.py": "x = 1\n", "demo/data.bin": b"\x00\xff", "demo/tests/test_server.py": "", "docs/conf.py": "", "examples/run.py": "",
        "tests/helper.py": "", "demo/test_unit.py": "import pytest\n", "demo/test_points.py": "def add_test_point(): ...\n",
        "demo-1.0.dist-info/METADATA": METADATA,
    }), "demo-1.0-py3-none-any.whl")
    # test_points.py is a real module with an unlucky name; only files that import a test library are tests.
    assert set(files) == {"demo/server.py", "demo/test_points.py", "requirements.txt", "requirements-optional.txt"}


def test_declared_dependencies_are_visible_and_sorted():
    files = read_archive(wheel({"demo.py": "", "demo-1.0.dist-info/METADATA": METADATA}), "demo-1.0-py3-none-any.whl")
    assert files["requirements.txt"].splitlines()[1:] == ["httpx>=0.27", "mcp>=1.2"]
    assert files["requirements-optional.txt"].splitlines()[1:] == ['pytest; extra == "dev"']
    changed = read_archive(wheel({"demo.py": "", "demo-1.0.dist-info/METADATA": METADATA.replace("mcp>=1.2", "mcp>=1.9")}), "demo-1.0-py3-none-any.whl")
    assert changed["requirements.txt"] != files["requirements.txt"]


def test_the_outer_folder_of_a_source_release_is_removed():
    data = source_release({"demo-1.0/server.py": "x = 1\n", "demo-1.0/PKG-INFO": METADATA, "demo-1.0/demo.egg-info/PKG-INFO": METADATA, "demo-1.0/setup.py": "setup()\n"})
    assert set(read_archive(data, "demo-1.0.tar.gz")) == {"server.py", "setup.py", "requirements.txt", "requirements-optional.txt"}
    assert set(read_archive(data, "demo-1.0.tar.gz", prefix="ser")) == {"ver.py"}


@pytest.mark.parametrize("name", ["../evil.py", "demo/../../evil.py", "/etc/evil.py", "C:/evil.py", "..\\evil.py", "\\evil.py", "../picture.png"])
def test_unsafe_names_are_refused(name, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for data, file in ((wheel({name: "x"}), "demo-1.0-py3-none-any.whl"), (source_release({name: "x"}), "demo-1.0.tar.gz")):
        with pytest.raises(ArchiveError, match="unsafe path"):
            read_archive(data, file)
    assert list(tmp_path.iterdir()) == []


def test_links_to_source_files_are_refused():
    with pytest.raises(ArchiveError, match="link"):
        read_archive(wheel({"demo/a.py": ""}, {"demo/server.py": "/etc/passwd"}), "demo-1.0-py3-none-any.whl")
    with pytest.raises(ArchiveError, match="link"):
        read_archive(source_release({"demo/a.py": ""}, {"demo/server.py": "../../secret.py"}), "demo.tar.gz")
    assert set(read_archive(source_release({"demo/a.py": ""}, {"demo/LICENSE": "../LICENSE"}), "demo.tar.gz")) == {"a.py"}


def test_a_file_that_appears_twice_is_refused():
    with pytest.warns(UserWarning, match="Duplicate name"):
        buffer = io.BytesIO(wheel({"demo/server.py": "safe = True\n"}))
        with zipfile.ZipFile(buffer, "a") as archive:
            archive.writestr("demo/server.py", "safe = False\n")
    with pytest.raises(ArchiveError, match="twice"):
        read_archive(buffer.getvalue(), "demo-1.0-py3-none-any.whl")


def test_huge_members_and_archives_are_refused(monkeypatch):
    monkeypatch.setattr(archives, "MAX_FILE", 1_000)
    with pytest.raises(ArchiveError, match="larger than"):
        read_archive(wheel({"demo/server.py": "#" * 1_001}), "demo-1.0-py3-none-any.whl")
    monkeypatch.setattr(archives, "MAX_TEXT", 1_500)
    with pytest.raises(ArchiveError, match="source text"):
        read_archive(wheel({"demo/a.py": "#" * 900, "demo/b.py": "#" * 900}), "demo-1.0-py3-none-any.whl")
    monkeypatch.setattr(archives, "MAX_MEMBERS", 3)
    with pytest.raises(ArchiveError, match="more than 3 files"):
        read_archive(wheel({f"demo/{number}.txt": "" for number in range(4)}), "demo-1.0-py3-none-any.whl")
    monkeypatch.setattr(archives, "MAX_UNPACKED", 50_000)
    with pytest.raises(ArchiveError, match="unpacks to more"):      # stops while unpacking, even in a file that is not read
        read_archive(source_release({"demo/data.bin": "0" * 200_000}), "demo.tar.gz")


def test_a_size_that_lies_does_not_help(monkeypatch):
    monkeypatch.setattr(archives, "MAX_FILE", 1_000)
    data = bytearray(wheel({"demo/server.py": "#" * 5_000}))
    for signature, offset in ((b"PK\x01\x02", 24), (b"PK\x03\x04", 22)):         # uncompressed size in both headers
        position = data.index(signature) + offset
        data[position:position + 4] = (10).to_bytes(4, "little")
    with pytest.raises(ArchiveError):
        read_archive(bytes(data), "demo-1.0-py3-none-any.whl")


@pytest.mark.parametrize("data", [b"", b"not an archive", gzip.compress(b"not a tar" * 100)])
def test_damaged_archives_raise_one_kind_of_error(data):
    for name in ("demo-1.0-py3-none-any.whl", "demo.tar.gz"):
        with pytest.raises(ArchiveError):
            read_archive(data, name)
    with pytest.raises(ArchiveError, match="unsupported"):
        read_archive(data, "demo.rar")


def test_text_is_decoded_the_way_python_reads_it():
    assert archives.decode("# coding: latin-1\nname = 'é'\n".encode("latin-1"), "a.py").endswith("name = 'é'\n")
    assert archives.decode(b"\xef\xbb\xbfx = 1\n", "a.py") == "x = 1\n"
    hidden = "# coding: utf-7\n+AG8-s = 1\n".encode()              # code that a UTF-8 reader would not see
    assert "os = 1" in archives.decode(hidden, "a.py")
    assert archives.decode(b"# coding: zlib_codec\nx = 1\n", "a.py").endswith("x = 1\n")
    assert archives.decode(b"x = '\xff'\n", "a.py") == "x = '\ufffd'\n"


# ---------------------------------------------------------------- releases

@pytest.fixture
def fake_pypi(monkeypatch):
    """One release with a wheel and a source release; returns the list of downloaded addresses."""
    files = {"demo-1.0-py3-none-any.whl": wheel({"demo/server.py": "x = 1\n", "demo-1.0.dist-info/METADATA": METADATA}),
             "demo-1.0.tar.gz": source_release({"demo-1.0/server.py": "x = 2\n"})}
    urls = [{"filename": name, "url": f"https://files.pythonhosted.org/{name}", "size": len(data), "packagetype": "bdist_wheel" if name.endswith("whl") else "sdist",
             "digests": {"sha256": hashlib.sha256(data).hexdigest()}} for name, data in files.items()]
    calls = []

    def download(url, limit=0):
        calls.append(url)
        return json.dumps({"urls": urls}).encode() if url.endswith("/json") else files[url.rsplit("/", 1)[1]]

    monkeypatch.setattr(archives, "download", download)
    monkeypatch.setattr(archives, "pins", dict)
    return calls, urls, files


def test_a_release_is_fetched_once_and_then_read_offline(fake_pypi, tmp_path):
    calls, _, _ = fake_pypi
    files = package_files("Demo", "1.0", tmp_path)
    assert files["demo/server.py"] == "x = 1\n" and len(calls) == 2           # the wheel is preferred
    assert package_files("demo", "1.0", tmp_path, offline=True) == files and len(calls) == 2
    assert [path.relative_to(tmp_path).as_posix() for path in tmp_path.rglob("*.*")] == ["pypi/demo-1.0.json.gz"]
    with pytest.raises(ArchiveError, match="not in the cache"):
        package_files("demo", "2.0", tmp_path, offline=True)


def test_a_wrong_hash_is_refused_and_not_cached(fake_pypi, tmp_path):
    _, urls, _ = fake_pypi
    urls[0]["digests"]["sha256"] = "0" * 64
    with pytest.raises(ArchiveError, match="SHA-256"):
        package_files("demo", "1.0", tmp_path)
    assert not list(tmp_path.rglob("*.gz"))


def test_a_pin_decides_over_pypi_and_over_the_cache(fake_pypi, tmp_path, monkeypatch):
    _, _, files = fake_pypi
    package_files("demo", "1.0", tmp_path)
    source = {"file": "demo-1.0.tar.gz", "sha256": hashlib.sha256(files["demo-1.0.tar.gz"]).hexdigest()}
    monkeypatch.setattr(archives, "pins", lambda: {"pypi": {"demo==1.0": source}})
    assert package_files("demo", "1.0", tmp_path)["server.py"] == "x = 2\n"   # the cached wheel is not the pinned file
    monkeypatch.setattr(archives, "pins", lambda: {"pypi": {"demo==1.0": {**source, "sha256": "1" * 64}}})
    with pytest.raises(ArchiveError, match="SHA-256"):
        package_files("demo", "1.0", tmp_path)


@pytest.mark.parametrize("package, version", [("../../demo", "1.0"), ("demo", "../1.0"), ("demo", ""), ("demo/x", "1"), ("", "1")])
def test_a_release_name_cannot_leave_the_cache_folder(package, version, tmp_path):
    with pytest.raises(ArchiveError, match="not a package release"):
        package_files(package, version, tmp_path)


def test_a_damaged_cache_file_is_ignored(fake_pypi, tmp_path):
    (tmp_path / "pypi").mkdir()
    for content in (b"", b"no gzip", gzip.compress(b"{"), gzip.compress(b'{"format": 0, "release": "demo==1.0", "files": {}}')):
        (tmp_path / "pypi" / "demo-1.0.json.gz").write_bytes(content)
        assert "demo/server.py" in package_files("demo", "1.0", tmp_path)


@pytest.mark.parametrize("url", ["http://pypi.org/x", "https://example.invalid/x", "file:///etc/passwd", "https://pypi.org.example.invalid/x"])
def test_only_known_hosts_are_contacted(url):
    with pytest.raises(ArchiveError, match="refusing"):
        archives.download(url)
