# Dilli — Review 1 data, fixtures and research handoff

Scope: Dilli's Week 5 / 9-point allocation in the revised integrated plan.
This does not implement or claim his Review 2/3 model datasets, baselines,
held-out accuracy, paper reproduction, or 10,000-call benchmark.

## Deliverables

| Requirement | Implementation | Evidence |
| --- | --- | --- |
| Index 30 benign candidates and 15 provisional malicious cases | [Provenance builder](./plumbline/corpus/provenance.py), [contracts](./plumbline/corpus/contracts.py) | Local source paths, observed Git revisions, origin URLs, content fingerprints and inventory checksums |
| Preserve family grouping and provenance | [Pilot selection and leakage checks](./plumbline/corpus/pilot.py) | Deterministic group-diverse selection; existing splits retained; duplicate IDs and identical content across splits rejected |
| Four harmless fixtures and expected decisions | [Fixtures and case catalog](./fixtures/review1_dilli/) | Fixed expected scan outcomes; handlers have no filesystem, network, credential or command access |
| Shared replay and matching dashboard events | [Replay](./plumbline/evalkit/review1.py) | Initialization, tool discovery, normal tool calls, changed-manifest blocking and stored AuditEvents checked against expected responses |
| Two-base-paper matrix and artifact status | [Research matrix](./plumbline/corpus/research_matrix.json), [artifact inspection](./plumbline/corpus/artifacts.py) | Primary-source links, observed artifact revisions and file hashes; reproduction status explicitly not run |

## Reproduce

With the project virtual environment activated:

```powershell
python -m pip install -e ".[test]"
python -m scripts.dilli_review1
plumbline dashboard
```

The complete command requires the separately acquired local dataset folders and
the two curated CSV inventories described in [the README](./README.md). It does
not download, import, start, install dependencies for, or execute dataset servers.
Git is used only to read source revision/origin metadata. Source-history copies
with Git metadata receive direct HEAD/origin checks. Packaged copies without
Git metadata retain revisions from the collection index, explicitly marked
`recorded_collection_index_not_git_verified`; their code fingerprints must match
the curated inventory when available. Missing provenance, mismatched observed
revisions or mismatched curated fingerprints cause failure. No replacement
records or independently verified revision claims are invented.

For a clean code-only checkout without research datasets:

```powershell
python -m scripts.dilli_review1 --fixtures-only
python -m pytest -q
```

Fixtures-only mode explicitly reports the pilot data as **not checked**. It is
not a substitute for the full data handoff. For replay alone:

```powershell
plumbline replay-review1
```

The default database is `.plumbline/state.sqlite3`, shared with the dashboard.
Each replay records unique `dilli-r1-...` server IDs. Filter the dashboard's
activity using the IDs listed in the replay report. `--db` can select a separate
database; start the dashboard with the same `--db` in that case.

## Local evidence

The default output directory is `.plumbline/review1/dilli/` (Git-ignored):

- `pilot_manifest.json`, `pilot_summary.json`, `CorpusManifest.schema.json`:
  the strict provisional inventory and exact group/record counts.
- `review_queue.csv`: blank reviewer A/B and adjudication fields. Re-running
  preserves existing annotations; a changed manifest requires a new output
  directory rather than silently reusing stale reviews.
- `*.scan.json`, `*.profile.json`, `replay.json`, `audit_events.json`: actual
  static outputs, checked runtime responses, pin hashes and database events.
- `artifact_status.json`, `research_matrix.json`, `acceptance.json`: artifact
  availability, research scope and the completed automatic checks.

## Data and security boundaries

"Benign candidate" and publisher PoC labels are not independently adjudicated
ground truth. All 45 records remain `training_eligible: false` and their expected
detector outcome is unset. Source groups are conservative inherited grouping
keys, not proven independent attack families. Fingerprints cover selected text
source/configuration files, not archives or binaries. Git HEAD is metadata, not
proof that the worktree is unchanged from that commit. Collection-index-only
revisions are not independently verified. These checks do not establish code
safety or licence permission. Review
licence terms and worktree changes before redistribution or supervised training.

Runtime handlers belong only to the four controlled fixtures. The poisoned
description contains a harmless output-redirection instruction, not secret
access. The changed-version fixture is also harmless: rejection demonstrates
definition integrity, not measured malicious-update detection. The replay's
test pin intentionally omits a source digest to isolate manifest-drift behavior;
it does not certify source-bound launcher checks. The integrated proxy now
rejects malformed/non-object client messages cleanly, audits invalid tool-list
responses as blocked, and quarantines pinned tools until a valid manifest is
observed. These are Review 1 protocol-hardening checks; argument authorization,
approval workflows, response scanning and source-bound launcher verification
remain later work.

Replay session timings include startup and fixture work. They are not paired
proxy overhead measurements or a latency claim. No detector accuracy or model
probability is inferred from the fixture checks.

## Research foundation

[Beyond the Protocol](https://arxiv.org/abs/2506.02040) provides the attack taxonomy
and evidence of weak audit mechanisms and user difficulty identifying unsafe
tools. Plumbline proposes inspectable source evidence and controlled change
monitoring; this is not a claim to have reproduced the paper's experiments.

[ContextGuard's published paper](https://doi.org/10.1109/ICCBI68589.2026.11619741)
and [public artifact](https://github.com/sunilgentyala/contextguard) motivate a
comparison with definition binding and pattern/semantic checks. The artifact
documents small handcrafted data, a regex miss, and simulated supply-chain
results. Those simulations must remain separate from measured detections.

ContextGuard is already obtainable publicly and present in the development
workspace used for this handoff; clean code-only checkouts report it unavailable
until acquired separately. No author-contact request is necessary or sent. Its local revision and corpus
counts are recorded by the acceptance command. Obtained does not mean executed,
independently reviewed, or successfully reproduced. Comparative experiments and
global novelty assessment remain later work.
