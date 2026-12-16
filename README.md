# Plumbline — Review 1 prototype

This is the **working skeleton**, not the finished security product. It includes
versioned contracts, canonical manifest hashing, a conservative Python fixture
scanner, controlled MCP-like servers, SQLite storage, a stdio JSON-RPC proxy,
manifest-drift quarantine, a read-only event dashboard, and optional pilot-corpus
preparation utilities. It never runs downloaded research servers.

This repository contains **implementation code and tiny controlled test fixtures
only**. Research datasets, generated corpus manifests, Word/PDF documents,
virtual environments, model weights and local databases are not included.

## Folder guide

| Folder | Contents |
| --- | --- |
| [plumbline/](./plumbline/) | Application: scanner, proxy, CLI, dashboard, schemas and storage |
| [fixtures/](./fixtures/) | Controlled demo servers |
| [tests/](./tests/) | Automated checks |
| [scripts/](./scripts/) | Corpus preparation and validation commands |
| .github/ | CI workflow |
| .vscode/ | Editor settings and dashboard launch task |
| .plumbline/ | Local runtime state and archived document-processing intermediates; ignored by Git |

Python dependencies, caches and editable-install metadata are hidden in the
VS Code Explorer, not deleted. Optional local `datasets/` and `docs/` folders
are excluded from Git.

## Setup and installation

Python 3.11+ is required.

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[test]"
python -m pytest -q
```

On Linux/macOS, activate with `source .venv/bin/activate` instead. The tests,
dashboard and fixture demos do not require research datasets.

## Demonstrate Review 1

```powershell
plumbline scan fixtures/servers/benign_echo
plumbline pin fixtures/servers/rugpull_v1 --server-id rugpull_demo
plumbline dashboard
```

In a second terminal, run the proxy with a controlled server command:

```powershell
plumbline run --server-id rugpull_demo -- python -m fixtures.servers.runtime fixtures/servers/rugpull_v1
```

Send JSON-RPC lines to its stdin. Request `tools/list` first, then `tools/call`.
To demonstrate a Rug Pull, launch `rugpull_v2` behind the same `rugpull_demo`
pin. The changed tool is quarantined, and the decision appears at
`http://127.0.0.1:8765/` or `/api/events`.

`scan` uses exit codes 0=ALLOW, 1=REVIEW, 2=BLOCK. Its current static analysis
supports only local fixture-style Python registrations via `tools.json`; it is
not a general MCP server scanner. The proxy validates only the tools/list hash
and tool name at this milestone; it does not yet enforce argument policy,
approval, response scanning, or safe auto-allow. A matching pin is not proof
that server behavior is safe. Do not point this prototype at untrusted servers.

## Data status

Dataset preparation is optional and requires separately acquired local files
`datasets/curated/benign_corpus_candidates.csv` and
`datasets/curated/malicious_corpus.csv`. These files are **not** in this repository.
When they are available, run:

```powershell
python -m scripts.build_pilot
python -m scripts.check_leakage
```

The resulting local pilot manifest selects 30 benign candidates and 15 malicious
PoCs. It is generated from curated candidate lists and excluded from Git. The 30
benign rows have **not** been independently verified; the 15 malicious rows
inherit publisher labels. The split check guards source-group overlap, but this
is not a frozen, adjudicated evaluation corpus. No accuracy claim should be
made from it yet.

## Next gate (Review 2)

General Python/TypeScript discovery, deeper reachability and data flow, update
grading, argument and response checks, approvals, evaluation metrics, and the
full dashboard remain to be implemented.
