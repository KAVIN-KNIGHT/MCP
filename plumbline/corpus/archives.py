"""Read published Python packages as text, in memory.

An archive is untrusted: nothing is unpacked to disk, imported, installed or run, and a name found inside one is
never used as a path on disk. An archive that cannot be read completely is refused, because a partial read could
hide the code that matters.

LIMITS: test, example, docs and benchmark folders are left out, so code a server imports from such a folder is not
seen. Compiled extensions and data files are not read.
"""
import gzip
import hashlib
import http.client
import io
import json
import os
import re
import tarfile
import tempfile
import time
import tokenize
import urllib.error
import urllib.parse
import urllib.request
import zipfile
import zlib
from collections.abc import Callable, Iterator
from email.parser import HeaderParser
from pathlib import Path
from typing import NamedTuple

from plumbline.common.hashing import IGNORED_PARTS, is_source_file

ROOT = Path(__file__).resolve().parents[2]
DATA = Path(__file__).resolve().parent / "data"

MAX_DOWNLOAD = 40_000_000       # bytes of one archive
MAX_UNPACKED = 200_000_000      # a tar has to be unpacked in memory to be listed
MAX_MEMBERS = 20_000
MAX_FILE = 5_000_000            # one source file
MAX_TEXT = 60_000_000           # all source files of one archive
CACHE_FORMAT = 1                # raise when the rules for reading an archive change

HOSTS = {"pypi.org", "files.pythonhosted.org", "raw.githubusercontent.com", "codeload.github.com"}
USER_AGENT = "static-release-check/1.0"

EXCLUDED_FOLDER = re.compile(r"(^|/)(tests?(-[\w-]+)?|examples?|docs?|benchmarks?)/", re.I)
TEST_NAME = re.compile(r"(^|/)(test_[^/]*|[^/]*_test)\.py$")
TEST_IMPORT = re.compile(r"^\s*(import|from)\s+(pytest|unittest)\b", re.M)


class ArchiveError(ValueError):
    """The archive is unsafe, too large, incomplete, or not the file that was expected."""


# ---------------------------------------------------------------- names and text

def safe_path(name: str) -> str:
    """The name as a relative POSIX path. Refuses names an installer could write outside the package folder."""
    parts = name.replace("\\", "/").split("/")
    if "\0" in name or name.startswith(("/", "\\")) or ".." in parts or re.match(r"[A-Za-z]:", name):
        raise ArchiveError(f"unsafe path in archive: {name[:80]!r}")
    return "/".join(part for part in parts if part not in ("", "."))


def is_wanted(path: str) -> bool:
    """Source and dependency files outside test, example, docs and benchmark folders."""
    file = Path(path)
    return is_source_file(file) and not EXCLUDED_FOLDER.search(path) and not IGNORED_PARTS.intersection(file.parts)


def is_test(path: str, text: str) -> bool:
    """A test outside a test folder. The name alone is not enough: test_points.py can be a real tool module."""
    return path.rsplit("/", 1)[-1] == "conftest.py" or bool(TEST_NAME.search(path) and TEST_IMPORT.search(text))


def decode(data: bytes, path: str = "") -> str:
    """Source text the way Python reads it (coding line, byte order mark). Undecodable bytes are replaced."""
    encoding = "utf-8-sig"
    if path.endswith(".py"):
        try:
            encoding = tokenize.detect_encoding(io.BytesIO(data).readline)[0]
        except (SyntaxError, LookupError):        # Python 3.15 already refuses a codec here that is no text encoding
            pass
    try:
        return data.decode(encoding, "replace")
    except LookupError:        # a coding line that names a codec which is not a text encoding
        return data.decode("utf-8-sig", "replace")


# ---------------------------------------------------------------- archives

class Member(NamedTuple):
    name: str
    size: int
    regular: bool              # False for links and device files
    read: Callable[[], bytes]


class _Bounded:
    """Stops a compressed stream that unpacks to far more than a real package would."""

    def __init__(self, stream, limit: int):
        self.stream, self.left = stream, limit

    def read(self, size: int = -1) -> bytes:
        data = self.stream.read(size)
        self.left -= len(data)
        if self.left < 0:
            raise ArchiveError(f"archive unpacks to more than {MAX_UNPACKED:,} bytes")
        return data


def _members(data: bytes, filename: str) -> Iterator[Member]:
    if filename.endswith((".whl", ".zip")):
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            for info in archive.infolist():
                if info.is_dir():
                    continue
                mode = (info.external_attr >> 16) & 0o170000
                if info.flag_bits & 1:
                    raise ArchiveError("archive is encrypted")
                yield Member(info.filename, info.file_size, mode in (0, 0o100000), lambda info=info: _read_zip(archive, info))
    elif filename.endswith((".tar.gz", ".tgz")):
        stream = _Bounded(gzip.GzipFile(fileobj=io.BytesIO(data)), MAX_UNPACKED)
        with tarfile.open(fileobj=stream, mode="r|") as archive:
            for info in archive:
                if not info.isdir():
                    yield Member(info.name, info.size, info.isreg(), lambda info=info: archive.extractfile(info).read())
    else:
        raise ArchiveError(f"unsupported archive type: {filename[-20:]!r}")


def _read_zip(archive: zipfile.ZipFile, info: zipfile.ZipInfo) -> bytes:
    with archive.open(info) as stream:
        return stream.read(MAX_FILE + 1)      # the size in the directory is only a claim


# METADATA of a wheel, or PKG-INFO of a source release with or without its outer folder.
WHEEL_METADATA, SOURCE_METADATA = re.compile(r"[^/]+\.dist-info/METADATA"), re.compile(r"([^/]+/)?PKG-INFO")


def read_archive(data: bytes, filename: str, prefix: str = "") -> dict[str, str]:
    """{path: text} of the source and dependency files, for one folder of the archive if `prefix` is given.

    The dependencies a package declares are added as `requirements.txt`, sorted, so a change is visible.
    """
    try:
        return _read(data, filename, prefix)
    except (zipfile.BadZipFile, zlib.error, tarfile.TarError, EOFError, OSError, NotImplementedError, RuntimeError, ValueError) as error:
        if isinstance(error, ArchiveError):
            raise
        raise ArchiveError(f"damaged archive: {type(error).__name__}: {error}") from error


def _read(data: bytes, filename: str, prefix: str) -> dict[str, str]:
    is_metadata = (WHEEL_METADATA if filename.endswith(".whl") else SOURCE_METADATA).fullmatch
    seen, roots, found, total = 0, set(), {}, 0
    for member in _members(data, filename):
        seen += 1
        if seen > MAX_MEMBERS:
            raise ArchiveError(f"archive has more than {MAX_MEMBERS:,} files")
        path = safe_path(member.name)
        roots.add(path.split("/", 1)[0] if "/" in path else "")
        if not (is_wanted(path) or is_metadata(path)):
            continue
        if not member.regular:
            raise ArchiveError(f"source file is a link: {path[:80]!r}")
        if not member.name.isprintable() or "\\" in member.name:
            raise ArchiveError(f"unusual characters in a source file name: {member.name[:80]!r}")
        if path in found:
            raise ArchiveError(f"the same file appears twice: {path[:80]!r}")      # which one is installed is not certain
        content = member.read() if member.size <= MAX_FILE else None
        if content is None or len(content) > MAX_FILE:
            raise ArchiveError(f"source file larger than {MAX_FILE:,} bytes: {path[:80]!r}")
        total += len(content)
        if total > MAX_TEXT:
            raise ArchiveError(f"archive has more than {MAX_TEXT:,} bytes of source text")
        found[path] = decode(content, path)
    if not filename.endswith(".whl") and len(roots) == 1 and "" not in roots:      # name-version/ around a source release
        found = {path.split("/", 1)[1]: text for path, text in found.items()}
    metadata = [path for path in found if is_metadata(path)]
    if len(metadata) > 1:
        raise ArchiveError("archive has more than one metadata file")
    declared = declared_dependencies(found.pop(metadata[0])) if metadata else {}
    files = {path[len(prefix):]: text for path, text in {**found, **declared}.items() if path.startswith(prefix)}
    return {path: text for path, text in sorted(files.items()) if not is_test(path, text)}


def declared_dependencies(metadata: str) -> dict[str, str]:
    """Declared dependencies as requirement files: `requirements.txt` for what every install adds.

    Extras are listed in `requirements-optional.txt`. That name is not a dependency file for the scanner, so a new
    development extra does not look like a change to the server.
    """
    lines = {" ".join(line.split()) for line in HeaderParser().parsestr(metadata).get_all("Requires-Dist") or []}
    optional = {line for line in lines if re.search(r";.*\bextra\b", line)}
    files = {"requirements.txt": lines - optional, "requirements-optional.txt": optional}
    return {name: "".join(f"{line}\n" for line in ["# From the package metadata", *sorted(group)]) for name, group in files.items()
            if group or name == "requirements.txt"}


# ---------------------------------------------------------------- download and cache

def _check_url(url: str) -> None:
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" or parts.hostname not in HOSTS:
        raise ArchiveError(f"refusing to download from {parts.scheme}://{parts.hostname}")


class _KnownHosts(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, message, headers, new_url):
        _check_url(new_url)
        return super().redirect_request(request, fp, code, message, headers, new_url)


def download(url: str, limit: int = MAX_DOWNLOAD) -> bytes:
    """GET from one of the hosts the corpus uses, with a size limit and three polite attempts."""
    _check_url(url)
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    for wait in (2, 6, None):
        try:
            with urllib.request.build_opener(_KnownHosts).open(request, timeout=60) as response:
                data = response.read(limit + 1)
            break
        except (urllib.error.URLError, TimeoutError, ConnectionError, http.client.HTTPException) as error:
            final = isinstance(error, urllib.error.HTTPError) and error.code not in (429, 500, 502, 503, 504)
            if wait is None or final:
                raise ArchiveError(f"download failed: {url}: {error}") from error
            time.sleep(wait)
    if len(data) > limit:
        raise ArchiveError(f"download larger than {limit:,} bytes: {url}")
    return data


def default_cache() -> Path:
    """`.plumbline/cache` in the checkout (ignored by Git), or in the current folder for an installed package."""
    if os.environ.get("PLUMBLINE_CACHE"):
        return Path(os.environ["PLUMBLINE_CACHE"])
    return (ROOT if (ROOT / "pyproject.toml").is_file() else Path.cwd()) / ".plumbline" / "cache"


def read_cache(path: Path) -> dict | None:
    """A cached record, or None if it is missing, damaged or written by other reading rules."""
    try:
        record = json.loads(gzip.decompress(path.read_bytes()))
    except (OSError, EOFError, ValueError, zlib.error):
        return None
    return record if isinstance(record, dict) and record.get("format") == CACHE_FORMAT else None


def write_cache(path: Path, record: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = gzip.compress(json.dumps({"format": CACHE_FORMAT, **record}, sort_keys=True).encode(), mtime=0)
    handle, temporary = tempfile.mkstemp(dir=path.parent, suffix=".part")
    with os.fdopen(handle, "wb") as stream:
        stream.write(data)
    os.replace(temporary, path)               # readers never see half a file


# ---------------------------------------------------------------- PyPI

def package_name(package: str) -> str:
    """The name as PyPI compares it: My_Server and my-server are the same package."""
    return re.sub(r"[-_.]+", "-", package).lower()


def release_name(package: str, version: str) -> str:
    """`name==version`. Both parts are checked, because they become a cache file name."""
    name = package_name(package)
    if not re.fullmatch(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?", name) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.!+_-]*", version):
        raise ArchiveError(f"not a package release: {package!r} {version!r}")
    return f"{name}=={version}"


def pins() -> dict[str, dict]:
    """The exact file and SHA-256 used for each pinned release, so a later upload cannot change the data."""
    merged: dict[str, dict] = {}
    for path in (DATA / "pins.json", DATA / "pins_heldout.json"):
        for source, entries in (json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}).items():
            merged.setdefault(source, {}).update(entries)
    return merged


def package_files(package: str, version: str, cache_dir: Path | None = None, offline: bool = False) -> dict[str, str]:
    """{path: text} of one PyPI release. Uses `cache_dir/pypi`, and the network only when the cache has no copy."""
    return package_record(package, version, cache_dir, offline)["files"]


def package_record(package: str, version: str, cache_dir: Path | None = None, offline: bool = False) -> dict:
    """The release with the file it was read from: keys `release`, `file`, `sha256`, `files`."""
    release = release_name(package, version)
    name, version = release.split("==")
    pin = pins().get("pypi", {}).get(release)
    cache = (cache_dir or default_cache()) / "pypi" / f"{name}-{version}.json.gz"
    record = read_cache(cache)
    if record and record.get("release") == release and (not pin or record.get("sha256") == pin["sha256"]):
        return record
    if offline:
        raise ArchiveError(f"{release} is not in the cache")
    file = _choose_file(json.loads(download(f"https://pypi.org/pypi/{name}/{version}/json")), release, pin)
    data = download(file["url"])
    digest = hashlib.sha256(data).hexdigest()
    if digest != file["digests"]["sha256"] or (pin and digest != pin["sha256"]):
        raise ArchiveError(f"SHA-256 of {file['filename']} is not the expected one")
    record = {"release": release, "file": file["filename"], "sha256": digest, "files": read_archive(data, file["filename"])}
    write_cache(cache, record)
    return record


def _choose_file(release_json: dict, release: str, pin: dict | None) -> dict:
    """The pinned file, or a wheel if there is one: the one without compiled code first, then the smallest."""
    files = [file for file in release_json["urls"] if file["packagetype"] in ("bdist_wheel", "sdist")]
    if pin:
        files = [file for file in files if file["filename"] == pin["file"]]
    if not files:
        raise ArchiveError(f"{release} has no {'pinned file ' + pin['file'] if pin else 'wheel or source release'} on PyPI")
    return min(files, key=lambda file: (file["packagetype"] != "bdist_wheel", "-none-any." not in file["filename"], file["size"], file["filename"]))
