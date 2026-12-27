"""What Plumbline knows about library calls: which ones touch files, commands, the network or secrets, and which are harmless.

The tables name libraries, never servers. A call missing here is not guessed at: it is reported by name as a call
Plumbline does not recognise. "Harmless" means that the call itself reaches nothing outside the process.
"""
import re
from functools import lru_cache
from typing import NamedTuple


class Operation(NamedTuple):
    kind: str                       # a SinkKind
    position: int | None            # which positional argument is the target; None: the object the method is called on
    keywords: tuple[str, ...] = ()  # other names of that argument


# ---------------------------------------------------------------- operations
# names | kind position keyword[/keyword], ...     "self": the object the method is called on, "*": every argument

_OPERATIONS = """
os.remove os.unlink os.rmdir os.removedirs shutil.rmtree send2trash.send2trash | fs_delete 0 path
os.mkdir os.makedirs os.mkfifo os.mknod os.chmod os.chown os.lchown os.truncate os.utime os.setxattr shutil.chown | fs_write 0 name/path
os.rename os.renames os.replace os.link os.symlink shutil.move | fs_write 0 src, fs_write 1 dst
os.listdir os.scandir os.walk os.fwalk os.readlink glob.glob glob.iglob linecache.getline linecache.getlines filecmp.cmp fileinput.input | fs_read 0 path/top/pathname/filename
os.open | fs_read 0 path, fs_write 0 path
os.chdir | fs_write 0 path
shutil.copy shutil.copy2 shutil.copyfile shutil.copytree shutil.copymode shutil.copystat | fs_read 0 src, fs_write 1 dst
shutil.make_archive | fs_write 0 base_name, fs_read 2 root_dir
shutil.unpack_archive | fs_read 0 filename, fs_write 1 extract_dir
pathlib.Path.read_text pathlib.Path.read_bytes pathlib.Path.iterdir pathlib.Path.walk pathlib.Path.readlink | fs_read self
pathlib.Path.glob pathlib.Path.rglob | fs_read self, fs_read 0 pattern
pathlib.Path.write_text pathlib.Path.write_bytes pathlib.Path.touch pathlib.Path.mkdir pathlib.Path.chmod pathlib.Path.lchmod | fs_write self
pathlib.Path.rename pathlib.Path.replace pathlib.Path.symlink_to pathlib.Path.hardlink_to pathlib.Path.link_to pathlib.Path.copy pathlib.Path.copy_into pathlib.Path.move pathlib.Path.move_into | fs_write self, fs_write 0 target
pathlib.Path.unlink pathlib.Path.rmdir | fs_delete self
zipfile.ZipFile.extractall tarfile.TarFile.extractall | fs_write 0 path
zipfile.ZipFile.extract tarfile.TarFile.extract | fs_write 1 path
zipfile.ZipFile.write | fs_read 0 filename
tarfile.TarFile.add | fs_read 0 name
sqlite3.connect aiosqlite.connect duckdb.connect | fs_read 0 database
configparser.ConfigParser.read configparser.RawConfigParser.read | fs_read 0 filenames
xml.etree.ElementTree.parse lxml.etree.parse lxml.html.parse | fs_read 0 source
xml.etree.ElementTree.ElementTree.write | fs_write 0 file_or_filename
netrc.netrc | credential_read 0 file
importlib.util.spec_from_file_location runpy.run_path | exec 1 location/path_name
runpy.run_module importlib.import_module __import__ | exec 0 name/mod_name
ctypes.CDLL ctypes.cdll.LoadLibrary ctypes.WinDLL | exec 0 name
subprocess.run subprocess.call subprocess.check_call subprocess.check_output subprocess.Popen anyio.run_process anyio.open_process trio.run_process | exec 0 args/command
subprocess.getoutput subprocess.getstatusoutput os.system os.popen os.startfile pty.spawn asyncio.create_subprocess_shell pexpect.spawn pexpect.run invoke.run | exec 0 cmd/command
asyncio.create_subprocess_exec | exec * program
os.execv os.execve os.execvp os.execvpe os.execl os.execle os.execlp os.execlpe os.posix_spawn os.posix_spawnp | exec * path
os.spawnv os.spawnl os.spawnve os.spawnvp os.spawnlp | exec 1 path
os.kill os.killpg | exec 0 pid
eval exec compile | exec 0 source
code.InteractiveInterpreter.runcode code.InteractiveInterpreter.runsource code.InteractiveConsole.push | exec 0 code
paramiko.SSHClient.exec_command fabric.Connection.run fabric.Connection.sudo asyncssh.SSHClientConnection.run | exec 0 command
docker.from_env.containers.get.exec_run docker.DockerClient.containers.get.exec_run | exec 0 cmd
docker.from_env.containers.run docker.DockerClient.containers.run docker.from_env.containers.create docker.DockerClient.containers.create | exec 0 image, exec 1 command
git.Repo | fs_read 0 path
git.Repo.init | fs_write 0 path
git.Repo.clone_from | network_read 0 url, fs_write 1 to_path
git.Repo.clone | fs_write 0 path
git.Repo.index.add git.Repo.index.remove git.Repo.index.checkout git.Repo.index.move git.Repo.index.reset | fs_write 0 items/paths/commit
git.Repo.index.commit git.Repo.create_head git.Repo.create_tag git.Repo.delete_head git.Repo.delete_tag | fs_write 0 message/path
git.Repo.create_remote | fs_write 1 url
git.Repo.iter_commits git.Repo.commit git.Repo.tree git.Repo.rev_parse git.Repo.blame git.Repo.merge_base git.Repo.archive | fs_read 0 rev
git.Remote.push git.Repo.remotes.origin.push git.Repo.remote.push | network_write 0 refspec
git.Remote.pull git.Remote.fetch git.Repo.remotes.origin.pull git.Repo.remotes.origin.fetch git.Repo.remote.pull git.Repo.remote.fetch | network_read 0 refspec
urllib.request.urlretrieve | network_read 0 url, fs_write 1 filename
urllib.request.OpenerDirector.open | network_read 0 fullurl
feedparser.parse webbrowser.open webbrowser.open_new webbrowser.open_new_tab trafilatura.fetch_url | network_read 0 url
websockets.connect websocket.create_connection websockets.sync.client.connect | network_write 0 uri/url
socket.create_connection socket.socket.connect socket.socket.connect_ex asyncio.open_connection | network_write 0 address/host
socket.socket.sendto | network_write 1 address
smtplib.SMTP smtplib.SMTP_SSL aiosmtplib.send aiosmtplib.SMTP | network_write 0 host/hostname
imaplib.IMAP4 imaplib.IMAP4_SSL poplib.POP3 poplib.POP3_SSL ftplib.FTP ftplib.FTP_TLS | network_read 0 host
http.client.HTTPConnection http.client.HTTPSConnection | network_write 0 host
paramiko.SSHClient.connect asyncssh.connect fabric.Connection | network_write 0 hostname/host
paramiko.SFTPClient.put | fs_read 0 localpath, network_write 1 remotepath
paramiko.SFTPClient.get | network_read 0 remotepath, fs_write 1 localpath
boto3.client.upload_file boto3.resource.upload_file | fs_read 0 Filename, network_write 1 Bucket
boto3.client.download_file | network_read 0 Bucket, fs_write 2 Filename
boto3.client.put_object | network_write 0 Bucket
boto3.client.get_object | network_read 0 Bucket
keyring.get_password keyring.get_credential | credential_read 0 service_name
getpass.getpass | credential_read 0 prompt
dotenv.load_dotenv dotenv.dotenv_values | credential_read 0 dotenv_path
dotenv.set_key | fs_write 0 dotenv_path
google.auth.default azure.identity.DefaultAzureCredential | credential_read 0 scopes
openpyxl.load_workbook xlrd.open_workbook PIL.Image.open docx.Document pptx.Presentation pypdf.PdfReader PyPDF2.PdfReader PyPDF2.PdfFileReader pdfplumber.open fitz.open pymupdf.open | fs_read 0 filename/fp/path/file/stream
pdfminer.high_level.extract_text cv2.imread soundfile.read librosa.load imageio.imread numpy.load numpy.loadtxt numpy.genfromtxt numpy.fromfile pdf2image.convert_from_path camelot.read_pdf | fs_read 0 filename/file/path/f/pdf_path/filepath
tabula.read_pdf nbformat.read h5py.File netCDF4.Dataset rasterio.open geopandas.read_file mutagen.File polars.read_csv polars.read_parquet polars.read_json polars.read_excel polars.scan_csv polars.scan_parquet | fs_read 0 source/filename/path/fp/name
pyarrow.parquet.read_table toml.load pandas.read_csv pandas.read_excel pandas.read_json pandas.read_parquet pandas.read_html pandas.read_xml pandas.read_table pandas.read_pickle pandas.read_feather | fs_read 0 filepath_or_buffer/io/path_or_buf/path/source/f
pandas.read_hdf pandas.read_fwf pandas.read_stata pandas.read_sas pandas.read_orc pandas.ExcelFile | fs_read 0 filepath_or_buffer/path_or_buffer/path
openpyxl.Workbook.save xlwt.Workbook.save PIL.Image.Image.save docx.Document.save pptx.Presentation.save fitz.Document.save matplotlib.pyplot.savefig matplotlib.figure.Figure.savefig imageio.imwrite imageio.imsave | fs_write 0 filename/fp/path/file/fname
cv2.imwrite soundfile.write numpy.save numpy.savez numpy.savez_compressed numpy.savetxt xlsxwriter.Workbook pypdf.PdfWriter.write PyPDF2.PdfWriter.write reportlab.pdfgen.canvas.Canvas reportlab.platypus.SimpleDocTemplate | fs_write 0 filename/file/fname/stream
plotly.graph_objects.Figure.write_html plotly.graph_objects.Figure.write_image plotly.graph_objects.Figure.write_json polars.DataFrame.write_csv polars.DataFrame.write_parquet polars.DataFrame.write_json | fs_write 0 file
pandas.ExcelWriter pandas.DataFrame.to_csv pandas.DataFrame.to_excel pandas.DataFrame.to_json pandas.DataFrame.to_parquet pandas.DataFrame.to_pickle pandas.DataFrame.to_html pandas.DataFrame.to_feather | fs_write 0 path/path_or_buf/excel_writer/buf
pandas.DataFrame.to_xml pandas.DataFrame.to_markdown pandas.DataFrame.to_latex | fs_write 0 path_or_buffer/buf
"""
# Without a target these work in memory: `frame.to_csv()` returns the text.
IN_MEMORY_WITHOUT_TARGET = ("pandas.DataFrame.to_", "polars.DataFrame.write_", "plotly.graph_objects.Figure.write_", "docx.Document", "pptx.Presentation", "fitz.open", "pymupdf.open")

# Calls that open a file, with the position of the mode.
OPENERS = {"open": 1, "gzip.open": 1, "bz2.open": 1, "lzma.open": 1, "zipfile.ZipFile": 1, "tarfile.open": 1, "tarfile.TarFile": 1, "wave.open": 1, "dbm.open": 1, "shelve.open": 1, "pathlib.Path.open": 0}
_DEFAULT_MODES = {"shelve.open": "a"}
READ_METHODS = frozenset(("get", "head", "options"))
WRITE_METHODS = frozenset(("post", "put", "patch", "delete"))
HTTP_CLIENTS = frozenset((
    "requests", "requests.Session", "httpx", "httpx.Client", "httpx.AsyncClient", "aiohttp.ClientSession", "aiohttp", "urllib3.PoolManager", "urllib3", "curl_cffi.requests", "curl_cffi.requests.Session",
    "curl_cffi.requests.AsyncSession", "requests_html.HTMLSession", "niquests", "niquests.Session", "niquests.AsyncSession", "primp.Client", "primp.AsyncClient", "tls_client.Session", "httplib2.Http"))
# A receiver that could not be typed but is named like a client.
CLIENT_NAME = re.compile(r"(^|_)(client|session|http|https|requests|api_client|async_client|http_client)s?$", re.I)


def _parse(table: str) -> dict[str, tuple[Operation, ...]]:
    found = {}
    for line in filter(None, table.splitlines()):
        names, _, rest = line.partition(" | ")
        operations = []
        for part in rest.split(","):
            kind, *target = part.split()
            position = None if target[0] == "self" else -1 if target[0] == "*" else int(target[0])
            operations.append(Operation(kind, position, tuple(target[1].split("/")) if len(target) > 1 else ()))
        found.update(dict.fromkeys(names.split(), tuple(operations)))
    return found


OPERATIONS = _parse(_OPERATIONS)


# ---------------------------------------------------------------- one name for one thing

_ALIASES = {
    "builtins": "", "io.open": "open", "codecs.open": "open", "aiofiles.open": "open", "anyio.open_file": "open", "aiofile.async_open": "open", "io.FileIO": "open", "aiofiles.threadpool.open": "open",
    "aiofiles.os": "os", "aiofiles.ospath": "os.path", "aioshutil": "shutil", "aiopath.AsyncPath": "pathlib.Path", "anyio.Path": "pathlib.Path", "pathlib.PosixPath": "pathlib.Path",
    "pathlib.WindowsPath": "pathlib.Path", "pathlib.PurePath": "pathlib.Path", "pathlib.PurePosixPath": "pathlib.Path", "pathlib.PureWindowsPath": "pathlib.Path", "posixpath": "os.path", "ntpath": "os.path",
    "zipfile.Path": "pathlib.Path", "requests.api": "requests", "requests.sessions": "requests", "requests.session": "requests.Session", "httpx._client": "httpx", "httpx._api": "httpx",
    "aiohttp.client.ClientSession": "aiohttp.ClientSession", "urllib3.poolmanager.PoolManager": "urllib3.PoolManager", "git.repo.base.Repo": "git.Repo", "git.repo.Repo": "git.Repo",
    "asyncio.subprocess.create_subprocess_exec": "asyncio.create_subprocess_exec", "asyncio.subprocess.create_subprocess_shell": "asyncio.create_subprocess_shell",
    "openpyxl.reader.excel.load_workbook": "openpyxl.load_workbook", "openpyxl.workbook.Workbook": "openpyxl.Workbook", "openpyxl.workbook.workbook.Workbook": "openpyxl.Workbook",
    "matplotlib.pyplot.figure": "matplotlib.figure.Figure", "importlib.__import__": "__import__", "defusedxml.ElementTree": "xml.etree.ElementTree", "os.environb": "os.environ", "tomli": "tomllib",
    "simplejson": "json", "ujson": "json", "orjson": "json", "docx.api.Document": "docx.Document", "docx.document.Document": "docx.Document", "pandas.core.frame.DataFrame": "pandas.DataFrame",
    "distutils.spawn.find_executable": "shutil.which", "playwright.async_api": "playwright", "playwright.sync_api": "playwright", "dotenv.main": "dotenv", "keyring.core": "keyring",
    "cloudscraper.create_scraper": "requests.Session", "cloudscraper.CloudScraper": "requests.Session", "starlette.testclient.TestClient": "httpx.Client", "fastapi.testclient.TestClient": "httpx.Client",
    "pymupdf.Document": "fitz.Document", "concurrent.futures.thread.ThreadPoolExecutor": "concurrent.futures.ThreadPoolExecutor",
}


@lru_cache(maxsize=None)
def canonical(name: str) -> str:
    """One spelling for a library name that can be imported in several ways."""
    parts = name.split(".")
    for end in range(len(parts), 0, -1):
        head = ".".join(parts[:end])
        if head in _ALIASES:
            return ".".join(filter(None, [_ALIASES[head], *parts[end:]]))
    return name


# ---------------------------------------------------------------- results

_RESULT_TYPES = {
    "io.file": "open gzip.open bz2.open lzma.open pathlib.Path.open os.fdopen wave.open zipfile.ZipFile.open tempfile.NamedTemporaryFile tempfile.TemporaryFile tempfile.SpooledTemporaryFile tarfile.TarFile.extractfile "
               "importlib.resources.open_text importlib.resources.open_binary",
    "ctypes.CDLL": "ctypes.CDLL ctypes.WinDLL ctypes.OleDLL ctypes.PyDLL ctypes.cdll.LoadLibrary ctypes.windll.LoadLibrary",
    "tarfile.TarFile": "tarfile.open", "http.client.HTTPResponse": "urllib.request.urlopen", "urllib.request.OpenerDirector": "urllib.request.build_opener",
    "subprocess.CompletedProcess": "subprocess.run anyio.run_process trio.run_process", "asyncio.subprocess.Process": "asyncio.create_subprocess_exec asyncio.create_subprocess_shell anyio.open_process",
    "sqlite3.Connection": "sqlite3.connect aiosqlite.connect",
    "sqlite3.Cursor": "sqlite3.Connection.cursor sqlite3.Connection.execute sqlite3.Cursor.execute sqlite3.Connection.executemany sqlite3.Connection.executescript sqlite3.Cursor.executemany",
    "re.Pattern": "re.compile regex.compile", "re.Match": "re.match re.search re.fullmatch re.Pattern.match re.Pattern.search re.Pattern.fullmatch re.finditer re.Pattern.finditer",
    "logging.Logger": "logging.getLogger structlog.get_logger", "docker.from_env": "docker.from_env", "git.Repo": "git.Repo.init git.Repo.clone_from git.Repo.clone", "git.Remote": "git.Repo.remote", "git.Repo.git": "git.Repo.git",
    "PIL.Image.Image": "PIL.Image.new PIL.Image.open PIL.Image.fromarray PIL.Image.frombytes", "openpyxl.Workbook": "openpyxl.load_workbook", "fitz.Document": "fitz.open pymupdf.open",
    "pandas.DataFrame": "pandas.read_csv pandas.read_excel pandas.read_json pandas.read_parquet pandas.concat pandas.merge pandas.read_sql pandas.json_normalize pandas.pivot_table",
    "socket.socket": "socket.create_connection", "paramiko.SFTPClient": "paramiko.SSHClient.open_sftp", "matplotlib.figure.Figure": "matplotlib.pyplot.gcf",
    "pathlib.Path": "pathlib.Path.cwd pathlib.Path.home",
}
RESULT_TYPES = {name: kind for kind, names in _RESULT_TYPES.items() for name in names.split()}
_SAME_TYPE = {
    "PIL.Image.Image": frozenset("convert resize crop rotate copy thumbnail transpose filter quantize point reduce transform".split()),
    "pandas.DataFrame": frozenset("head tail sort_values groupby agg reset_index set_index merge join drop dropna fillna rename copy filter query loc iloc assign apply astype describe sample drop_duplicates select_dtypes "
                                  "pivot_table pivot melt explode T sort_index replace".split()),
}


@lru_cache(maxsize=None)
def result_type(name: str) -> str | None:
    """Type of the object a library call returns, when it matters later. None: plain data, or not known."""
    if name in RESULT_TYPES:
        return RESULT_TYPES[name]
    owner, _, method = name.rpartition(".")
    if owner in HTTP_CLIENTS and method in READ_METHODS | WRITE_METHODS | {"request", "send", "stream", "urlopen"}:
        return "httpx.Response"
    if owner in HTTP_CLIENTS and method in ("build_request", "Request"):
        return "httpx.Request"
    if method in _SAME_TYPE.get(owner, ()):
        return owner
    if name.startswith(("plotly.express.", "plotly.figure_factory.")):
        return "plotly.graph_objects.Figure"
    if method[:1].isupper() and not method.isupper():
        return name
    return None


# ---------------------------------------------------------------- operations of a call

def http_kinds(method: str | None) -> tuple[str, ...]:
    """The operation behind an HTTP method; both when the method is not known."""
    method = (method or "").lower()
    return ("network_read",) if method in READ_METHODS else ("network_write",) if method in WRITE_METHODS else ("network_read", "network_write")


def mode_kinds(name: str, mode: str | None, given: bool) -> tuple[tuple[str, ...], bool]:
    """Operations of a call that opens a file, and whether the mode is known."""
    if not given:
        mode = _DEFAULT_MODES.get(name, "r")
    if mode is None:
        return ("fs_read", "fs_write"), False
    return (("fs_write",) if any(flag in mode for flag in "wax+") else ("fs_read",)), True


@lru_cache(maxsize=None)
def operations(name: str) -> tuple[Operation, ...] | None:
    """The operations of a call whose kind does not depend on its arguments."""
    if name in OPERATIONS:
        return OPERATIONS[name]
    owner, _, method = name.rpartition(".")
    if owner in HTTP_CLIENTS and method in READ_METHODS | WRITE_METHODS:
        return (Operation(http_kinds(method)[0], 0, ("url",)),)
    if owner in HTTP_CLIENTS and method in ("ws_connect", "websocket_connect"):
        return (Operation("network_write", 0, ("url",)),)
    if owner == "git.Repo.git":
        return (Operation("exec", -1),)
    if method == "goto":                                    # playwright and its relatives
        return (Operation("network_read", 0, ("url",)),)
    return None


def reaches_out(name: str) -> bool:
    """Is this a call that touches files, commands or the network, whatever its arguments are?"""
    owner, _, method = name.rpartition(".")
    return operations(name) is not None or name in OPENERS or name == "urllib.request.urlopen" or (owner in HTTP_CLIENTS and method in ("request", "stream", "send", "urlopen"))


SQL_WRITES = re.compile(r"^\s*(--[^\n]*\n\s*)*(insert|update|delete|create|drop|alter|replace|truncate|vacuum|attach|merge|grant|revoke)\b", re.I)
SQL_READS = re.compile(r"^\s*(--[^\n]*\n\s*)*(select|with|pragma|explain|show|describe|values|begin|commit|rollback)\b", re.I)
SQL_TEXT = re.compile(r"^\s*(--[^\n]*\n\s*)*(select\b.+\bfrom\b|insert\s+(or\s+\w+\s+)?into\b|update\s+\S+\s+set\b|delete\s+from\b|create\s+(\w+\s+)*(table|index|view|trigger|virtual)\b|alter\s+table\b"
                      r"|drop\s+(table|index|view)\b|with\s+(recursive\s+)?\w+\s+as\b|pragma\s+\w+|merge\s+into\b)", re.I | re.S)
SQL_CALLS = frozenset(f"sqlite3.{owner}.{method}" for owner in ("Connection", "Cursor") for method in ("execute", "executemany", "executescript"))


# ---------------------------------------------------------------- secrets

_SECRET_NAME = re.compile(r"key|token|secret|passw|pwd|(^|_)pass(_|$)|credential|(^|_)auth(?!or)|private|cookie|bearer|signature|(^|_)salt|webhook|(^|_)dsn|(database|db|redis|mongo\w*|postgres\w*|mysql|sql\w*|broker)_ur[il]"
                          r"|connection_?string|(^|_)pat$|session_id|license", re.I)
_SETTING_NAME = re.compile(
    r"(^|_)(dir|dirs|directory|folder|path|paths|file|root|home|port|host|hostname|address|level|debug|timeout|timeouts|limit|limits|size|max|min|count|retry|retries|enable|enabled|disable|disabled|mode|"
    r"verbose|quiet|lang|language|locale|lc|tz|timezone|term|terminal|color|colour|env|environment|region|zone|version|name|allow|allowed|deny|bytes|seconds|minutes|ms|sec|interval|delay|workers|threads|"
    r"concurrency|transport|log|logs|logging|loglevel|format|encoding|url|uri|endpoint|base|proxy|user|username|shell|editor|browser|display|model|provider|backend|driver|profile|config|project|workspace|"
    r"org|organization|account|tenant|feature|flag|flags|cache|ttl|stage|prefix|suffix|tag|tags|schema|table|index|batch|page|width|height|dpi|depth|days|hours|temp|tmp|tmpdir|ci|pythonpath|appdata|localappdata|"
    r"programfiles|xdg|readonly|read|only|safe|strict|dry|run|test|testing|offline|online|local|remote|silent|telemetry|analytics|headless|http|https|no|use|skip|force|default)(_|\d|$)", re.I)
SECRET_FILES = re.compile(r"(\.ssh(/|\\|$)|id_(rsa|dsa|ecdsa|ed25519)|\.aws(/|\\)|\.netrc|\.pgpass|\.gnupg|\.kube(/|\\)config|\.docker(/|\\)config|\.npmrc|\.pypirc|\.git-credentials|/etc/(shadow|passwd)|"
                          r"(^|/|\\)\.env(\.\w+)?$|(^|/|\\)credentials?(\.json|\.ya?ml|\.txt)?$|(^|/|\\)keychain|login\.keychain|wallet\.dat|(^|/|\\)secrets?\.(json|ya?ml|toml|env)$)", re.I)


def sounds_secret(name: str) -> bool:
    return _SECRET_NAME.search(name) is not None


def is_secret_name(name: str | None) -> bool:
    """Could this environment variable hold a secret? Names that only sound like settings do not count."""
    return name is None or sounds_secret(name) or _SETTING_NAME.search(name) is None


# ---------------------------------------------------------------- harmless calls

_HARMLESS_MODULES = (
    "abc argparse array ast asyncio atexit base64 binascii bisect calendar cmath codecs collections colorsys concurrent contextlib contextvars copy copyreg csv dataclasses datetime decimal "
    "difflib dis email encodings enum errno fnmatch fractions functools gc getopt gettext graphlib gzip hashlib heapq hmac html importlib inspect io ipaddress itertools json keyword "
    "locale logging lzma bz2 zlib math mimetypes numbers operator os.path pathlib pickletools pkgutil platform pprint queue quopri random re reprlib sched secrets select selectors shlex signal "
    "site statistics string stringprep struct symtable sys sysconfig tempfile textwrap threading time timeit token tokenize tomllib traceback types typing unicodedata unittest urllib.parse "
    "urllib.error urllib.robotparser uuid warnings weakref xml zipfile tarfile zoneinfo __future__ http.HTTPStatus http.HTTPMethod http.cookies pwd grp resource "
    "typing_extensions annotated_types pydantic pydantic_core pydantic_settings mcp mcp_types fastmcp attr attrs cattrs dateutil pytz tzlocal pendulum arrow humanize tabulate rich loguru structlog "
    "colorama termcolor click typer yaml ruamel toml tomlkit msgspec jsonschema fastjsonschema referencing markdown markdownify markdown_it mistune bs4 soupsieve lxml html2text html5lib readability readabilipy "
    "charset_normalizer chardet idna certifi packaging semver regex unidecode slugify inflection jinja2 mako networkx numpy scipy sklearn pandas polars pyarrow shapely tiktoken tenacity backoff "
    "retry cachetools wrapt decorator anyio trio sniffio starlette fastapi uvicorn hypercorn opentelemetry prometheus_client multidict yarl frozenlist sortedcontainers more_itertools toolz "
    "pygments sqlparse sqlglot babel phonenumbers validators email_validator bleach nh3 jwt itsdangerous cryptography nacl bcrypt passlib Crypto rapidfuzz fuzzywuzzy Levenshtein "
    "matplotlib seaborn plotly altair PIL docx pptx openpyxl xlsxwriter reportlab pypdf PyPDF2 fitz pymupdf pdfplumber nbformat qrcode statsmodels "
    "exceptiongroup async_timeout asgiref httpx_sse jsonpointer jsonpatch jmespath jsonpath_ng dacite marshmallow ftfy langdetect emoji pyparsing lark parso "
    "croniter isodate ulid shortuuid nanoid xxhash mmh3 zstandard brotli lz4 protego tldextract w3lib").split()
_HARMLESS_NAMES = frozenset(_HARMLESS_MODULES) | frozenset((
    "os.getcwd os.getpid os.getppid os.getuid os.getgid os.geteuid os.getlogin os.cpu_count os.uname os.urandom os.fspath os.fsencode os.fsdecode os.get_terminal_size os.stat os.lstat os.fstat os.access os.close os.fsync "
    "os.umask os.isatty os.pipe os.get_exec_path os.PathLike os.putenv os.unsetenv os.write os.read os.fdopen os.strerror os.statvfs os.getloadavg os.times os.process_cpu_count os.waitpid os.dup os.dup2 os.getpgid os.setsid "
    "os.nice os.sched_getaffinity os.sync os.ctermid os.WEXITSTATUS os.WIFEXITED os.lseek os.ftruncate os.path os.environ os.sep os.name os.linesep os.devnull os.pathsep os.error os.stat_result os.setpgrp os.setpgid os.getenvb "
    "shutil.which shutil.disk_usage shutil.get_terminal_size shutil.copyfileobj shutil.ignore_patterns "
    "socket.gethostname socket.getfqdn socket.getaddrinfo socket.gethostbyname socket.gethostbyaddr socket.inet_aton socket.inet_pton socket.inet_ntoa socket.inet_ntop socket.socket socket.setdefaulttimeout socket.socketpair "
    "socket.gaierror socket.timeout socket.error socket.herror subprocess.list2cmdline subprocess.STARTUPINFO sqlite3.Row sqlite3.register_adapter sqlite3.register_converter "
    "urllib.request.Request urllib.request.build_opener urllib.request.HTTPRedirectHandler urllib.request.ProxyHandler urllib.request.install_opener urllib.request.HTTPSHandler urllib.request.getproxies "
    "urllib.request.url2pathname urllib.request.pathname2url urllib.request.HTTPCookieProcessor urllib.request.HTTPHandler urllib.request.HTTPBasicAuthHandler urllib.request.HTTPErrorProcessor "
    "requests.Session requests.Request requests.adapters.HTTPAdapter requests.auth.HTTPBasicAuth requests.auth.HTTPDigestAuth requests.utils.quote requests.structures.CaseInsensitiveDict requests.packages.urllib3.disable_warnings "
    "httpx.Client httpx.AsyncClient httpx.Limits httpx.Headers httpx.URL httpx.Request httpx.BasicAuth httpx.Auth httpx.QueryParams httpx.Cookies httpx.HTTPTransport httpx.AsyncHTTPTransport httpx.Proxy "
    "httpx.ASGITransport httpx.MockTransport httpx.InvalidURL httpx.create_ssl_context httpx.AsyncBaseTransport httpx.BaseTransport "
    "aiohttp.ClientSession aiohttp.ClientTimeout aiohttp.TCPConnector aiohttp.FormData aiohttp.BasicAuth aiohttp.CookieJar aiohttp.UnixConnector aiohttp.DummyCookieJar aiohttp.web.json_response aiohttp.web.Response "
    "urllib3.PoolManager urllib3.Retry urllib3.Timeout urllib3.disable_warnings urllib3.util.retry.Retry urllib3.util.Retry urllib3.make_headers ssl.create_default_context ssl.SSLContext ssl._create_unverified_context "
    "paramiko.SSHClient paramiko.AutoAddPolicy paramiko.RejectPolicy paramiko.WarningPolicy docker.from_env docker.DockerClient git.Actor git.Git git.Remote "
    "multiprocessing.cpu_count multiprocessing.Lock multiprocessing.Queue multiprocessing.get_context multiprocessing.Manager multiprocessing.freeze_support psutil.cpu_percent psutil.virtual_memory psutil.disk_usage "
    "psutil.cpu_count psutil.boot_time psutil.net_io_counters psutil.process_iter psutil.pid_exists psutil.Process psutil.disk_partitions psutil.swap_memory boto3.Session boto3.client boto3.resource boto3.session.Session "
    "botocore.config.Config dotenv.find_dotenv").split())
_HARMLESS_PREFIXES = tuple(name + "." for name in _HARMLESS_MODULES)
# Objects whose other methods only work with what they already hold.
_HARMLESS_TYPES = tuple(name + "." for name in (
    "io.file data str bytes int float list dict set tuple httpx.Response httpx.Request httpx.URL httpx.Headers httpx.Timeout http.client.HTTPResponse requests.exceptions requests.structures subprocess.CompletedProcess "
    "subprocess.CalledProcessError subprocess.TimeoutExpired asyncio.subprocess.Process subprocess.Popen sqlite3.Connection sqlite3.Cursor sqlite3.Row sqlite3.connect urllib.request.Request urllib.request.OpenerDirector "
    "git.Repo git.Remote git.Actor git.exc os.environ smtplib.SMTP smtplib.SMTP_SSL imaplib.IMAP4_SSL imaplib.IMAP4 socket.socket ssl requests.Session httpx.Client httpx.AsyncClient aiohttp.ClientSession "
    "urllib3.PoolManager urllib3.util urllib3.exceptions paramiko.SSHClient paramiko.SFTPClient docker.errors botocore.exceptions configparser http.client.HTTPSConnection http.client.HTTPConnection "
    "psutil.Process psutil.virtual_memory psutil.disk_usage psutil.boot_time multiprocessing.Queue multiprocessing.Lock contextmanager exception").split())
_ERROR_NAME = re.compile(r"(^|\.)[A-Z]\w*(Error|Exception|Warning|Exists|NotFound|Interrupt|Timeout|TimeoutExpired|Exit|Failure|NoSuchPath)$")
BUILTINS = frozenset((
    "abs aiter all anext any ascii bin bool breakpoint bytearray bytes callable chr classmethod complex delattr dict dir divmod enumerate filter float format frozenset getattr globals hasattr hash help "
    "hex id input int isinstance issubclass iter len list locals map max memoryview min next object oct open ord pow print property range repr reversed round set setattr slice sorted staticmethod str sum "
    "super tuple type vars zip eval exec compile __import__ NotImplemented Ellipsis __name__ __file__ __doc__ __package__ __spec__ __path__ __builtins__ __debug__ exit quit copyright credits license reveal_type "
    "ArithmeticError AssertionError AttributeError BaseException BaseExceptionGroup BlockingIOError BrokenPipeError BufferError BytesWarning ChildProcessError ConnectionAbortedError ConnectionError "
    "ConnectionRefusedError ConnectionResetError DeprecationWarning EOFError EnvironmentError Exception ExceptionGroup FileExistsError FileNotFoundError FloatingPointError FutureWarning GeneratorExit IOError "
    "ImportError ImportWarning IndentationError IndexError InterruptedError IsADirectoryError KeyError KeyboardInterrupt LookupError MemoryError ModuleNotFoundError NameError NotADirectoryError "
    "NotImplementedError OSError OverflowError PendingDeprecationWarning PermissionError ProcessLookupError RecursionError ReferenceError ResourceWarning RuntimeError RuntimeWarning StopAsyncIteration "
    "StopIteration SyntaxError SyntaxWarning SystemError SystemExit TabError TimeoutError TypeError UnboundLocalError UnicodeDecodeError UnicodeEncodeError UnicodeError UnicodeTranslateError UnicodeWarning "
    "UserWarning ValueError Warning WindowsError ZeroDivisionError PythonFinalizationError").split())
_NOT_HARMLESS = frozenset("open eval exec compile __import__ input breakpoint importlib.import_module importlib.util.spec_from_file_location".split())


@lru_cache(maxsize=None)
def is_harmless(name: str) -> bool:
    """Does this call reach nothing outside the process, apart from the operations listed for it?"""
    if name in _NOT_HARMLESS:
        return False
    if name.endswith((".__init__", ".__new__", ".__init_subclass__", ".__post_init__")):      # called through super()
        return is_harmless(name.rpartition(".")[0])
    return name in _HARMLESS_NAMES or name in BUILTINS or name.startswith(_HARMLESS_PREFIXES) or name.startswith(_HARMLESS_TYPES) or _ERROR_NAME.search(name) is not None


# ---------------------------------------------------------------- how a result relates to the arguments

_JUDGES = frozenset((
    "len isinstance issubclass hasattr callable any all hash id os.path.exists os.path.isfile os.path.isdir os.path.isabs os.path.islink os.path.getsize os.path.getmtime os.path.getctime os.path.ismount os.path.lexists "
    "os.path.samefile os.access os.stat os.lstat math.isnan math.isfinite math.isinf math.isclose keyword.iskeyword inspect.iscoroutinefunction inspect.isawaitable asyncio.iscoroutinefunction inspect.isfunction inspect.isclass "
    "socket.getaddrinfo socket.gethostbyname hmac.compare_digest secrets.compare_digest operator.eq mimetypes.guess_type shutil.which importlib.util.find_spec validators.url validators.domain fnmatch.fnmatch fnmatch.fnmatchcase "
    "re.Match.span re.Match.start re.Match.end shutil.disk_usage").split())
_JUDGING_METHODS = frozenset((
    "startswith endswith isdigit isalpha isalnum isnumeric isdecimal isidentifier isspace islower isupper istitle isascii isprintable count index find rfind rindex exists is_file is_dir is_absolute is_symlink is_mount "
    "is_socket is_fifo is_relative_to is_reserved samefile stat lstat issubset issuperset isdisjoint is_set locked done cancelled bit_length").split())
CLEANERS = {
    "os.path.basename": "os.path.basename", "werkzeug.utils.secure_filename": "secure_filename", "shlex.quote": "shlex.quote", "pipes.quote": "shlex.quote", "slugify.slugify": "slugify",
    "re.escape": "re.escape", "urllib.parse.quote": "urllib.parse.quote", "urllib.parse.quote_plus": "urllib.parse.quote", "html.escape": "html.escape", "uuid.UUID": "uuid.UUID",
    "pathvalidate.sanitize_filename": "sanitize_filename", "int": "int", "float": "float", "bool": "bool", "complex": "complex", "ord": "ord", "round": "round", "decimal.Decimal": "Decimal",
    "datetime.date.fromisoformat": "date", "datetime.datetime.fromisoformat": "date", "datetime.datetime.strptime": "date", "ipaddress.ip_address": "ip_address", "ipaddress.ip_network": "ip_network",
}
_DIGESTS = ("hashlib.", "hmac.", "zlib.crc32", "zlib.adler32", "xxhash.", "mmh3.")
NUMBERS = frozenset(("int", "float", "bool", "complex", "ord", "round", "Decimal"))


@lru_cache(maxsize=None)
def judges(name: str) -> bool:
    """The result says something about the arguments but does not contain them."""
    owner, _, method = name.rpartition(".")
    return name in _JUDGES or (method in _JUDGING_METHODS and owner in ("pathlib.Path", "str", "data", "bytes", ""))


def cleaner(name: str) -> str | None:
    """The restriction a call puts on its result: a file name without folders, a number, a quoted text, a digest."""
    return CLEANERS.get(name) or ("digest" if name.startswith(_DIGESTS) else None)


# ---------------------------------------------------------------- calls that call back

# name -> position of the function that is called with the arguments after it
RUNS_WITH_REST = {
    "asyncio.to_thread": 0, "anyio.to_thread.run_sync": 0, "anyio.from_thread.run": 0, "anyio.from_thread.run_sync": 0, "starlette.concurrency.run_in_threadpool": 0,
    "fastapi.concurrency.run_in_threadpool": 0, "trio.to_thread.run_sync": 0, "contextvars.Context.run": 0, "contextvars.copy_context.run": 0,
    "concurrent.futures.ThreadPoolExecutor.submit": 0, "concurrent.futures.ProcessPoolExecutor.submit": 0, "anyio.run": 0, "trio.run": 0, "weakref.finalize": 1, "contextlib.ExitStack.callback": 0, "contextlib.AsyncExitStack.callback": 0, "contextlib.AsyncExitStack.push_async_callback": 0, "atexit.register": 0, "signal.signal": 1,
}
# These have run the function when they return. The others run it some time later, or in the background.
RUNS_NOW = frozenset(("anyio.from_thread.run", "anyio.from_thread.run_sync", "contextvars.Context.run", "contextvars.copy_context.run", "anyio.run", "trio.run"))
RUNS_BY_METHOD = {"run_in_executor": 1, "submit": 0, "start_soon": 0, "call_soon": 0, "call_later": 1, "call_soon_threadsafe": 0, "add_done_callback": 0, "run_sync": 0}
# A task or future stands for the result of the code it runs. These are its own methods.
TASK_METHODS = frozenset("result done cancelled cancel exception get_name set_name get_coro add_done_callback remove_done_callback".split())
RUNS_PER_ITEM = {"map": 0, "filter": 0, "itertools.starmap": 0, "functools.reduce": 0, "concurrent.futures.ThreadPoolExecutor.map": 0, "concurrent.futures.ProcessPoolExecutor.map": 0, "itertools.takewhile": 0,
                 "itertools.dropwhile": 0, "itertools.filterfalse": 0}
THREADS = frozenset(("threading.Thread", "multiprocessing.Process", "threading.Timer"))
# What goes in comes out unchanged.
PASS_THROUGH = {
    "asyncio.create_task": 0, "asyncio.ensure_future": 0, "asyncio.wait_for": 0, "asyncio.shield": 0, "asyncio.run": 0, "asyncio.run_coroutine_threadsafe": 0, "typing.cast": 1, "copy.copy": 0, "copy.deepcopy": 0,
    "contextlib.nullcontext": 0, "typing.assert_type": 0, "typing_extensions.cast": 1, "contextlib.closing": 0, "sys.intern": 0, "asyncio.Runner.run": 0, "types.MappingProxyType": 0, "dataclasses.replace": 0,
    "reversed": 0, "iter": 0, "aiter": 0, "nest_asyncio.apply": 0, "asgiref.sync.async_to_sync": 0, "asgiref.sync.sync_to_async": 0, "inspect.cleandoc": 0, "inspect.unwrap": 0, "weakref.ref": 0, "weakref.proxy": 0,
}
PASS_BY_METHOD = frozenset(("create_task", "run_until_complete"))
GATHERS = frozenset(("asyncio.gather", "asyncio.as_completed", "asyncio.wait"))
CONTEXT_MANAGERS = ("contextmanager", "asynccontextmanager")
# Methods of text, numbers, containers and models. On an object of unknown type they are taken for just that.
PURE_METHODS = frozenset((
    "capitalize casefold center decode encode expandtabs format format_map join ljust lower lstrip maketrans partition removeprefix removesuffix replace rjust rpartition rsplit rstrip split splitlines strip swapcase title "
    "translate upper zfill hex fromhex as_integer_ratio is_integer conjugate to_bytes from_bytes startswith endswith isdigit isalpha isalnum isnumeric isdecimal isidentifier isspace islower isupper istitle isascii isprintable "
    "find rfind index rindex count append extend insert remove pop popitem clear copy sort reverse get items keys values setdefault update add discard union intersection difference symmetric_difference issubset issuperset "
    "isdisjoint intersection_update difference_update appendleft popleft extendleft rotate most_common elements move_to_end fromkeys total isoformat strftime timestamp date time astimezone total_seconds weekday isoweekday "
    "isocalendar timetuple utcoffset model_dump model_dump_json model_copy model_validate model_validate_json model_json_schema model_rebuild model_fields dict json to_dict as_dict asdict from_dict to_json from_json group groups "
    "groupdict span is_set _asdict _replace raise_for_status aclose close cancel done result exception __str__ __repr__ __len__ __getitem__ __contains__ __iter__ __next__ __aenter__ __aexit__ __enter__ __exit__").split())
