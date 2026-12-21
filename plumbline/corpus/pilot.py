"""Build a 30/15 provisional pilot manifest from already-curated data."""
import csv
import json
from pathlib import Path


def select_diverse(rows: list[dict], count: int) -> list[dict]:
    if count < 1:
        raise ValueError('Selection count must be positive')
    groups = {}
    ids = set()
    for row in rows:
        if not row.get('sample_id') or row['sample_id'] in ids:
            raise ValueError('Missing or duplicate sample_id')
        if not row.get('source_group') or not row.get('split'):
            raise ValueError('Missing source_group or split')
        ids.add(row['sample_id'])
        groups.setdefault(row['source_group'], []).append(row)
    for group in groups.values():
        group.sort(key=lambda r: r['sample_id'])
    selection = []
    for index in range(max((len(g) for g in groups.values()), default=0)):
        for group in sorted(groups):
            if index < len(groups[group]):
                selection.append(groups[group][index])
                if len(selection) == count:
                    return selection
    raise ValueError(f'Need {count} unique records; only {len(selection)} available')


def build(root: Path, output: Path) -> list[dict]:
    curated = root / "datasets" / "curated"
    selection: list[dict] = []
    for file, count, label in (("benign_corpus_candidates.csv", 30, "benign_candidate"), ("malicious_corpus.csv", 15, "malicious_poc")):
        with (curated / file).open(newline="", encoding="utf-8") as handle:
            rows = list(csv.DictReader(handle))
        # Preserve source-group split assignments. No content is executed or relabelled.
        selected = select_diverse(rows, count)
        if len(selected) != count:
            raise ValueError(f"Only {len(selected)} rows available in {file}")
        selection.extend({key: row.get(key, "") for key in ("sample_id", "source_dataset", "source_group", "local_path", "split", "label", "label_review_status", "attack_family", "repository_url")} for row in selected)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps({"schema_version": "1.0", "status": "provisional_not_ground_truth", "records": selection}, indent=2), encoding="utf-8")
    return selection


def check_leakage(records: list[dict]) -> None:
    groups: dict[str, str] = {}
    identities = set()
    fingerprints = {}
    families = {}
    for row in records:
        if not row.get('source_group') or not row.get('split'):
            raise ValueError('Missing source_group or split')
        if row.get('sample_id'):
            if row['sample_id'] in identities:
                raise ValueError('Duplicate sample_id')
            identities.add(row['sample_id'])
        group, split = row["source_group"], row["split"]
        if group in groups and groups[group] != split:
            raise ValueError(f"Source group {group} crosses {groups[group]} and {split}")
        groups[group] = split
        family = row.get('family_id')
        if family:
            if family in families and families[family] != split:
                raise ValueError(f'Family {family} crosses splits')
            families[family] = split
        digest = row.get('content_sha256')
        if digest:
            if digest in fingerprints and fingerprints[digest] != split:
                raise ValueError('Identical source content crosses splits')
            fingerprints[digest] = split
