"""Reproduce Dilli's Review 1 inventory, artifact status and controlled replay."""
import argparse
import json
from pathlib import Path

from plumbline.corpus.artifacts import inspect_artifacts
from plumbline.corpus.contracts import PilotManifest
from plumbline.corpus.provenance import prepare, export_review_queue, load
from plumbline.evalkit.review1 import replay

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=Path('.plumbline/review1/dilli'))
    parser.add_argument('--db', type=Path, default=Path('.plumbline/state.sqlite3'))
    parser.add_argument('--fixtures-only', action='store_true', help='Run controlled replay without requiring downloaded datasets')
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    matrix = ROOT / 'plumbline/corpus/research_matrix.json'
    (args.output / 'research_matrix.json').write_bytes(matrix.read_bytes())
    manifest = None
    if not args.fixtures_only:
        manifest_path = args.output / 'pilot_manifest.json'
        manifest = prepare(ROOT, manifest_path)
        records = load(manifest_path)
        queue = args.output / 'review_queue.csv'
        if not queue.exists():
            export_review_queue(manifest, queue)
        else:
            import csv
            with queue.open(newline='', encoding='utf-8') as handle:
                existing = {(r['sample_id'],r['revision'],r['content_sha256']) for r in csv.DictReader(handle)}
            expected = {(r.sample_id,r.revision,r.content_sha256) for r in records}
            if existing != expected:
                raise ValueError('Existing review queue refers to different sources. Preserve it and choose a new --output directory.')
        (args.output / 'CorpusManifest.schema.json').write_text(json.dumps(PilotManifest.model_json_schema(), indent=2), encoding='utf-8')
        (args.output / 'pilot_summary.json').write_text(json.dumps({'records':len(records),'benign_candidates':sum(r.label=='benign_candidate' for r in records),'malicious_pocs':sum(r.label=='malicious_poc' for r in records),'source_groups':len({r.source_group for r in records}),'git_origins_verified':sum(r.origin_verified for r in records),'collection_revision_only':sum(not r.origin_verified for r in records),'inventory_code_fingerprints_matched':sum(r.inventory_fingerprint_matches is True for r in records),'training_eligible':0,'source_execution':'none','family_status':'inherited source groups; not independently adjudicated'}, indent=2), encoding='utf-8')
    artifact_status = inspect_artifacts(ROOT)
    (args.output / 'artifact_status.json').write_text(json.dumps(artifact_status, indent=2), encoding='utf-8')
    result = replay(ROOT, args.output, args.db)
    result['pilot_records'] = len(manifest.records) if manifest else None
    result['pilot_status'] = 'provenance_evidence_recorded_labels_provisional' if manifest else 'not_checked_fixtures_only'
    result['artifact_status'] = artifact_status
    (args.output / 'acceptance.json').write_text(json.dumps(result, indent=2), encoding='utf-8')
    print(json.dumps(result, indent=2))
    raise SystemExit(0 if result['passed'] else 1)


if __name__ == '__main__':
    main()
