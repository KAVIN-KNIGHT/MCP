# Plumbline

**Plumbline notices when an update gives an MCP tool more power than you approved, even if its name, description and
arguments stay the same.** It stops the tools that changed, says what changed, and lets the others keep running.

MCP servers give AI assistants tools: read a file, search a database, send a message. You look at a server once and allow
it. Then it is updated. Clients compare what a server *says* about its tools, but the code behind an unchanged description
can lose a safety check. Plumbline reads the code of both versions, compares what each tool can really do, and asks you
again where it changed or cannot be told.

![The review page: read_note could only read files inside the notes folder, now it can read any file](docs_src/images/review.png)

This is a final-year student project. It supports MCP servers written in Python that talk over stdio. Read
[Limits](#limits) before you rely on it.

## Try it in two minutes

You need Python 3.11 or newer.

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .\.venv\Scripts\Activate.ps1
python -m pip install -e ".[test]"
```

`hidden_v1` is a small notes server. `hidden_v2` is its update: same names, same descriptions, but the check that keeps
`read_note` inside the notes folder is gone.

```bash
plumbline approve fixtures/servers/hidden_v1 --server-id notes
plumbline diff notes fixtures/servers/hidden_v2
```

```text
TOOL       GRADE  STATUS                    WHY
read_note  BLOCK  stopped until you decide  `name` could only read files inside `<server>/notes`; now it can read any file.

No relevant change found in 2 tools, so the approval carries over: list_notes, count_words.
```

Decide in the browser at <http://127.0.0.1:8765>, or in the terminal:

```bash
plumbline dashboard
plumbline decide notes read_note deny
```

`python -m plumbline.dashboard.demo_data` opens the dashboard with sample servers instead.

## Protect a server you use

1. Approve the version you have looked at: `plumbline approve path/to/server --server-id my-server`
2. In your MCP client, start Plumbline instead of the server. Everything after `--` is the server's own start command:

```json
{
  "mcpServers": {
    "my-server": {
      "command": "/full/path/to/.venv/bin/plumbline",
      "args": ["run", "--server-id", "my-server", "--source", "/full/path/to/server",
               "--", "python", "/full/path/to/server/server.py"]
    }
  }
}
```

All commands use one database in your own state folder: `~/Library/Application Support/Plumbline` on macOS,
`~/.local/state/plumbline` on Linux, `%LOCALAPPDATA%\Plumbline` on Windows. `PLUMBLINE_DB` or `--db` names another file. After an update, unchanged tools keep working. A stopped tool
answers the assistant with a refusal that tells it to ask you. If the start-up code or the dependencies changed, the server is not
started at all until you decide, because that code runs before any call could be stopped.

| Option of `run` | Effect |
| --- | --- |
| `--approval-timeout 60` | A stopped call waits up to 60 seconds for your decision. |
| `--keep-limits` | A stopped tool may still run inside the folder or list it was approved with. Only the arguments of the call are checked. |
| `--approved-limits` | New, macOS only. A stopped tool may run in a locked copy of the server that reaches no more than the approved version could. If it tries to, you are asked and told what it tried. An experiment: no tool of the real packages we measured qualifies yet, see [docs_src/approved_limits.md](docs_src/approved_limits.md). |
| `--withhold-flagged` | Results whose text looks like an instruction to the assistant are held back. |
| `--correlate` | Ask when one session reads something and then sends it. |
| `--strict` | Ask before every call that is not confirmed to be read-only. |

**Start commands.** Plumbline has to be sure that the command runs the code you approved:

| Command after `--` | What happens |
| --- | --- |
| `python FOLDER/server.py`, or `python -m package` started in the folder, with `--source FOLDER` | Runs, confirmed |
| Console script, `uv run server.py`, `uvx package` with `--source FOLDER` | Runs with a warning. An installed copy may run instead of the folder you approved, and changes in that copy are **not** seen |
| `python other.py FOLDER`, `python -c "..."` | Refused, other code would run |
| `python -I` or `-E` behind another starter | Refused, unchecked compiled files could run |

## How an update is graded

Every tool is compared with the version **you approved for that tool**, not with the previous release.

| What changed for the tool | Grade |
| --- | --- |
| Nothing it can reach, or the same reach and the same checks | COSMETIC, the approval carries over |
| A check was added | COSMETIC, noted as safer |
| An argument reaches more, a check is gone, or there is a new kind of operation | BLOCK, stopped until you decide |
| A check or its limit changed, or an argument reaches a call Plumbline does not know | REVIEW, stopped until you decide |
| Something could be checked before and cannot be checked any more | REVIEW, stopped until you decide |
| Start-up code or dependencies changed | REVIEW for the server as a whole, not started until you decide |

COSMETIC needs evidence. If two versions cannot be compared, the answer is REVIEW. The text model can raise a REVIEW; it can
never approve a tool or lower a grade.

## Commands

| Command | What it does |
| --- | --- |
| `plumbline scan FOLDER` | Reads a server's code and records what each tool can do. Approves nothing. |
| `plumbline approve FOLDER` | Approves a first version, or single tools with `--tool`. An update that needs a decision is shown first and not approved, unless you add `--yes`. |
| `plumbline diff SERVER_ID FOLDER` | Compares an update with what you approved. `--details` shows both sides. |
| `plumbline status`, `history`, `requests` | What may run, every version and decision, and calls that wait for you. |
| `plumbline decide SERVER_ID TOOL approve` | Decides one tool, `deny` refuses it. `--request N` answers one single question. The tool `'*'` stands for start-up code and dependencies; denying it stops the whole version. |
| `plumbline causes SERVER_ID` | Stopped tools that wait because of the same change. |
| `plumbline decide-cause SERVER_ID CAUSE approve` | One answer, or `deny`, for all tools of one cause. It is stored for each tool. |
| `plumbline run --server-id ID -- COMMAND` | Starts a server behind the proxy. |
| `plumbline dashboard` | Shows everything in the browser, on this computer only. |
| `plumbline events`, `sessions` | What the proxy decided. |
| `plumbline eval`, `corpus`, `models` | Repeats the experiments. |

`scan` and `diff` end with exit code 0 (nothing to decide), 1 (review) or 2 (blocked), so they can be used in a build.

## Results

Main experiment: 108 updates that nobody who built the rules had seen, run once with frozen rules.

| Method | Risky updates caught (45) | Tools asked about in ordinary updates (666) | Harmless rewrites stopped (15) |
| --- | --- | --- | --- |
| **Plumbline** | **43 (96%)** | **197 (30%)** | **15** |
| Any change in the code a tool reaches | 43 (96%) | 210 (32%) | 15 |
| Any change in the source, whole server | 45 (100%) | 666 (100%) | 15 |
| Changed tool definitions, as clients compare today | 0 | 0 | 0 |

So Plumbline finds what a check of definitions cannot see and asks about far fewer tools than an alarm for the whole server. It
does **not** recognise harmless rewrites, and it catches no more than the simple rule "the code of this tool changed"; what it adds
is the reason. The target of 25% was missed. It adds 0.24 ms to a call. **No person has confirmed the labels yet**, so do not quote
these numbers in a paper before that. All results: [reports/SUMMARY.md](reports/SUMMARY.md), rules of the test:
[docs_src/evaluation_protocol.md](docs_src/evaluation_protocol.md).

## Limits

- **"Not flagged" does not mean "safe".** Plumbline reports what it found in the code it could follow. It does not prove that a
  server is harmless, and an attacker who knows the rules can try to avoid them.
- **Python only.** Servers in other languages are not analysed. Installed packages outside the server's folder are noticed when
  the declared dependency changes, not when their code changes.
- **The proxy sees messages, not actions.** It stops a call before it reaches the server. It cannot see what a tool does inside
  the server once the call is allowed. This is not a sandbox.
- **Resources and prompts** of a server pass through and are logged. Their text is scanned, but versions are not compared.
- **The first approval is your judgement.** Plumbline compares with what you approved. If that version was already bad, only the
  scan warnings point to it.
- **The locked copies need macOS**, and no server built with the official MCP library was tried in one yet. On other systems a stopped tool
  stays stopped.
- **Tested on macOS, Linux and Windows** up to 27 December 2026; what was added later was tested on macOS only. No commercial MCP client
  has been tried; the tests use a client written for this project.

## Safety of the project itself

Servers are read as text. `scan`, `approve` and `diff` never import or run them; only `run` starts the server you name. The
database is readable only by you, access tokens and keys in well-known formats are masked before they are stored, and the dashboard
accepts connections from this computer only. Nothing is sent anywhere. `plumbline corpus fetch` downloads public packages
for the experiments, as text and only when you call it.

## For developers

| Folder | Contents |
| --- | --- |
| `plumbline/static` | Reads the code and follows arguments to operations |
| `plumbline/update` | Compares two versions and grades the difference |
| `plumbline/store`, `service.py` | Versions, decisions and the rules for what may run |
| `plumbline/proxy`, `policy` | Sits between client and server and enforces the decisions |
| `plumbline/confine` | Locked copies of a server for stopped tools (`--approved-limits`) |
| `plumbline/causes.py` | Puts stopped tools with the same reason together |
| `plumbline/dashboard`, `cli` | Browser and command line |
| `plumbline/ml`, `fusion` | Text model; combined score (experiments only) |
| `plumbline/corpus`, `attacks`, `evalkit` | Test data, scripted attacks and experiments |
| `fixtures` | Harmless servers and version pairs written for this project |
| `docs_src` | Evaluation rules and the guide for labelling |

```bash
python -m pytest -q                    # no network and no datasets needed
plumbline corpus check                 # test data: no server in two splits, labels consistent
plumbline eval report                  # one summary of all result files in reports/
```

The scanner, proxy, dashboard and text model need only `pydantic` and `typer`. Training needs `pip install -e ".[ml]"`, and the
MiniLM comparison `".[minilm]"` (Python 3.11 to 3.14).

**Coming from the Review 1 prototype:** old databases are imported, but approvals have to be given again, because the prototype
did not record what a tool could reach. `plumbline pin` still works as another name for `approve`. The Review 1 notes are in
[KAVIN_REVIEW1.md](./KAVIN_REVIEW1.md).

Licence: Apache-2.0. Research datasets are not part of this repository; `plumbline corpus` stores references and labels only.
