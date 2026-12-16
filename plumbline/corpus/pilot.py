"""Build a 30/15 provisional pilot manifest from already-curated data."""
import csv
import json
from pathlib import Path


def build(root: Path, output: Path) -> list[dict]:
    curated = root / "datasets" / "curated"
    selection: list[dict] = []
    for file, count, label in (("benign_corpus_candidates.csv", 30, "benign_candidate"), ("malicious_corpus.csv", 15, "malicious_poc")):
        with (curated / file).open(newline="", encoding="utf-8") as handle:
            rows = list(csv.DictReader(handle))
        # Preserve source-group split assignments. No content is executed or relabelled.
        selected = rows[:count]
        if len(selected) != count:
            raise ValueError(f"Only {len(selected)} rows available in {file}")
        selection.extend({key: row.get(key, "") for key in ("sample_id", "source_dataset", "source_group", "local_path", "split", "label", "label_review_status", "attack_family", "repository_url")} for row in selected)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps({"schema_version": "1.0", "status": "provisional_not_ground_truth", "records": selection}, indent=2), encoding="utf-8")
    return selection


def check_leakage(records: list[dict]) -> None:
    groups: dict[str, str] = {}
    for row in records:
        group, split = row["source_group"], row["split"]
        if group in groups and groups[group] != split:
            raise ValueError(f"Source group {group} crosses {groups[group]} and {split}")
        groups[group] = split
