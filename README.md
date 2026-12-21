# Plumbline — integrated Review 1 prototype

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
supports local `tools.json`/`server.py` fixtures and simple top-level
`@mcp.tool` registrations with literal metadata. It follows module-level helper
functions and simple local imports to a bounded depth; it is not a general MCP
server scanner or whole-program safety proof. The proxy validates the tools/list
manifest and tool name, and fails closed when the listing is malformed. It does
not yet enforce argument policy, approval, response scanning, or safe auto-allow.
A matching pin is not proof that server behavior is safe. Do not point this
prototype at untrusted servers.

## Kavin's revised Review 1 acceptance

The scanner emits capability evidence, unresolved-call locations, per-field
regex scores and versioned feature contracts. Scores are rule-based, not
trained probabilities. Reproduce the static acceptance reports and schemas:

```powershell
python -m scripts.review1_acceptance
plumbline features fixtures/servers/benign_echo
python -m pytest -q --junitxml=.plumbline/review1/tests.xml
```

For the optional CPU MiniLM environment required by the revised Review 1 plan:

```powershell
python -m pip install -e ".[ml-smoke]"
python -m plumbline.ml.minilm_smoke
```

The first smoke run downloads official ONNX weights and a tokenizer from
`sentence-transformers/all-MiniLM-L6-v2` into `.plumbline/models/`. It runs only
three harmless sentences, records the exact model revision/checksums and
package versions, and validates finite, normalized, repeatable 384-dimensional
embeddings. It does not train a classifier, classify attacks or execute dataset
code. After download, use `--offline --revision <recorded-model-revision>` to
repeat without network access. All weights and generated reports remain local
and ignored by Git. See [Kavin's Review 1 handoff](./KAVIN_REVIEW1.md) for scope,
acceptance criteria and the feature contract.

## Data status

Dilli's Review 1 handoff adds strict provenance checks, group-diverse pilot
selection, four harmless fixtures, expected outcomes, and a shared replay:

```powershell
python -m scripts.dilli_review1
# Without downloaded datasets, run only controlled integration checks:
python -m scripts.dilli_review1 --fixtures-only
plumbline replay-review1
```

See [Dilli's handoff](./DILLI_REVIEW1.md) for outputs, the two-base-paper matrix,
artifact status, review-queue preservation, and remaining manual review work.
The full handoff keeps all candidate labels ineligible for training.

## Integrated four-member Review 1 acceptance

Run the consolidated flow to produce one local acceptance report for Kavin,
Nitish, Dilli, and Bhuvan:

```powershell
python -m scripts.review1_all
```

It runs static acceptance and only the controlled fixture replay, then confirms
that scans, pins, and runtime events are available through the shared SQLite
store used by the dashboard. It never executes dataset servers. The report is
written to `.plumbline/review1/all-members/four_member_acceptance.json` and is
ignored by Git. This is an implementation/integration gate, not an attack
detection accuracy claim.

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
