# Kavin — revised Review 1 allocation

This handoff covers Kavin's Week 5 allocation in the revised integrated plan,
not all four members' work and not Kavin's Review 2/3 deliverables.

## Acceptance matrix

| Required output | Implementation | Reproduction/evidence |
| --- | --- | --- |
| Python AST and keyword/regex baseline | [scanner](./plumbline/static/scanner.py), [text scorer](./plumbline/static/text_score.py) | Static acceptance script and scanner tests |
| Supported annotation evidence | [benign echo](./fixtures/servers/benign_echo/) | ALLOW, restrictive hints consistent within analyzed scope |
| Contradictory annotation evidence | [annotation writer](./fixtures/servers/annotation_writer/) | REVIEW, `fs_write` line evidence, read-only claim violated |
| Reachable sensitive operations | [bounded analyzer](./plumbline/static/reach.py) | Helper/import tests; filesystem, command, network and environment patterns |
| Unresolved calls and explicit uncertainty | [unresolved fixture](./fixtures/servers/unresolved_call/) | REVIEW, unresolved location/reason, restrictive hints unverifiable |
| Text and fusion feature schema | [contracts/extractor](./plumbline/common/features.py) | Round-trip validation, finite/range checks and generated JSON Schemas |
| Local MiniLM dependency/inference | [ONNX CPU smoke test](./plumbline/ml/minilm_smoke.py) | Actual generated PASS/FAIL report with model and dependency versions |

## Run the acceptance checks

From the repository root with the environment activated:

```powershell
python -m pytest -q --junitxml=.plumbline/review1/tests.xml
python -m scripts.review1_acceptance
plumbline scan fixtures/servers/benign_echo
plumbline scan fixtures/servers/annotation_writer
plumbline scan fixtures/servers/unresolved_call
plumbline features fixtures/servers/benign_echo
```

REVIEW scans intentionally exit 1 and BLOCK scans exit 2. This is a security
verdict, not a failed test. The static acceptance script never invokes fixture
handlers. The writer and unresolved fixtures are for static demonstration;
do not dispatch them in the runtime replay. Existing runtime tests use the
controlled benign and rug-pull fixtures.

The script writes four scan reports, capability profiles and feature exports,
plus JSON Schemas and an acceptance summary under `.plumbline/review1/`.
It checks ALLOW/verified, REVIEW/violated, REVIEW/unverifiable and
BLOCK/suspicious-description outcomes. All evidence stays local and Git-ignored.

## Feature handoff for later model work

`TextFieldFeatures` version `text-v1` includes field path, character/word counts,
invisible-Unicode count, rule-hit IDs, rule score and scorer version. Tool and
nested parameter descriptions are scored independently. The scores are
explicitly tagged `rule_based_not_probability`.

`FusionFeatures` version `fusion-v1` includes server/tool/source identity,
maximum text-rule score, text-rule-hit count, annotation violation count,
unresolved calls and counts for the seven supported sink kinds. The fixed
`FUSION_VECTOR_ORDER` defines numeric input order. Identity and label fields
are excluded from the vector. Later runtime/response/update fields are null
until observed, never silently encoded as zero risk. Records start unlabelled;
reviewed outcome labels and source-family splits must be supplied separately.

Model training, learned probabilities, calibration and the MiniLM classifier
comparison are Review 2 work, not claimed here. Existing schema-version 1.0
contracts retain their fields; newly added evidence fields have defaults so
older stored records can still load. Scorer and feature versions identify the
new semantics, including conservative review of sensitive operations.

## MiniLM dependency and inference smoke test

```powershell
python -m pip install -e ".[ml-smoke]"
python -m plumbline.ml.minilm_smoke
```

Backend: ONNX Runtime, `CPUExecutionProvider`, two intra-op threads. Model:
[all-MiniLM-L6-v2](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2).
Uses the published ONNX model and tokenizer, attention-mask mean pooling and
L2 normalization, following the model card. No downloaded Python model code
is imported; no cloud inference service is used. The first run requires network
for the public model download. Subsequent runs can be offline:

```powershell
python -m plumbline.ml.minilm_smoke --offline --revision <exact-revision-from-report>
```

The report `.plumbline/review1/minilm_smoke.json` records PASS only after
inference completes and shape, finite-values, normalization and repeatability
checks pass. It records the model revision, weight/tokenizer SHA-256 hashes,
package versions, test sentences and first-batch timing. That timing is not
a full latency benchmark. Similarities are not maliciousness probabilities.
Failure returns a nonzero exit code and a FAIL report, never a placeholder PASS.

## Supported scope and limitations

- Local Python directories with `tools.json` plus `server.py`, or simple
  top-level `@mcp.tool` declarations with literal metadata. The discovery output
  is approximate static metadata, not a runtime `tools/list` capture.
- Module-level helper functions and simple local imports are resolved to six
  call edges. Recursion is visited once; depth/file/parse limits and unknown
  calls are recorded as unresolved. Scanned source is never imported.
- The seven sink categories are syntactic API patterns. Import aliases are
  recognized; dynamic dispatch, imported third-party implementations, complex
  methods/receivers and unsupported constructs are not fully resolved.
- Conservative filesystem/network patterns may produce false positives.
  An unknown file mode is not assumed read-only. Potential writes can
  contradict a non-destructive claim because overwriting is not ruled out.
- `verified` means the declared restriction is consistent within this bounded
  model, not that every behavior is safe. A permissive `readOnlyHint: false`
  can be consistent; it does not authorize prompt-free execution.
- The analyzer is handler-centric: module initialization, decorators' execution,
  default-argument side effects, external library internals and arbitrary
  Python operator overloading are not proven safe. Full Python capability
  analysis remains later work. No soundness or real-world accuracy is claimed.
- Regex scores and static findings are review evidence, not independently
  adjudicated labels. No research dataset is used as a substitute for safe
  runtime testing or manually reviewed ground truth.

Changes are local until explicitly pushed; models, datasets and generated
evidence must remain excluded from the code-only repository.
