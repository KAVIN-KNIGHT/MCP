import csv
import json
from pathlib import Path

import pytest

from plumbline.corpus.contracts import PilotManifest
from plumbline.corpus.pilot import check_leakage, select_diverse
from plumbline.corpus.provenance import origin_identity, verify_row, fingerprint, export_review_queue, legacy_code_fingerprint
from plumbline.evalkit.review1 import replay

ROOT = Path(__file__).resolve().parents[1]


def test_selection_uses_multiple_groups_before_variants():
    rows = [{'sample_id':f'a-{i:02}', 'source_group':'a', 'split':'train'} for i in range(12)]
    rows += [{'sample_id':'b-1','source_group':'b','split':'test'}]
    selected = select_diverse(rows, 3)
    assert [r['source_group'] for r in selected] == ['a', 'b', 'a']


def test_leakage_rejects_identical_content_across_groups():
    with pytest.raises(ValueError, match='Identical source'):
        check_leakage([{'sample_id':'a','source_group':'a','split':'train','content_sha256':'abc'}, {'sample_id':'b','source_group':'b','split':'test','content_sha256':'abc'}])
    with pytest.raises(ValueError, match='Family'):
        check_leakage([{'source_group':'a','family_id':'same','split':'train'}, {'source_group':'b','family_id':'same','split':'test'}])


def test_origins_support_equivalent_ssh_and_https_without_accepting_other_hosts():
    assert origin_identity('git@github.com:Owner/Repo.git') == origin_identity('https://github.com/owner/repo')
    assert origin_identity('https://github.com/owner/repo') != origin_identity('https://github.com.evil.invalid/owner/repo')


def row_fixture(tmp_path, monkeypatch):
    root = tmp_path / 'datasets/example'
    root.mkdir(parents=True)
    (root / '.git').mkdir()
    (root / 'server.py').write_text('def echo(text):\n    return text\n', encoding='utf-8')
    (root / 'LICENSE').write_text('Test fixture only', encoding='utf-8')
    def git_value(path, *args):
        return '1' * 40 if args[0] == 'rev-parse' else 'git@github.com:owner/example.git'
    monkeypatch.setattr('plumbline.corpus.provenance.git_value', git_value)
    row = {'sample_id':'demo','source_dataset':'test inventory','source_group':'owner','local_path':'example','repository_url':'https://github.com/owner/example','head_commit':'1'*40,'label':'benign_candidate','label_review_status':'pending_independent_review','split':'test'}
    return root, row


def test_provenance_records_do_not_promote_candidate_labels(tmp_path, monkeypatch):
    _, row = row_fixture(tmp_path, monkeypatch)
    record = verify_row(tmp_path, row)
    assert record.revision_matches_inventory is True
    assert not record.training_eligible
    assert record.expected_outcome == 'not_adjudicated'
    assert record.source_file_count == 1


def test_revision_mismatch_and_path_traversal_fail(tmp_path, monkeypatch):
    _, row = row_fixture(tmp_path, monkeypatch)
    with pytest.raises(ValueError, match='Revision mismatch'):
        verify_row(tmp_path, {**row, 'head_commit':'2'*40})
    with pytest.raises(ValueError, match='traversal'):
        verify_row(tmp_path, {**row, 'local_path':'../elsewhere'})


def test_snapshot_revision_is_explicitly_unverified_but_inventory_hash_is_checked(tmp_path):
    folder = tmp_path / 'datasets/Connor/PoCs/demo'
    folder.mkdir(parents=True)
    (folder / 'server.py').write_text('def echo(text):\n    return text\n', encoding='utf-8')
    (tmp_path / 'datasets/README.md').write_text('| Connor | [Connor](./Connor/) | https://github.com/yiheng98/Connor | `' + '2'*40 + '` |\n', encoding='utf-8')
    row = {'sample_id':'snapshot','source_dataset':'Connor/PoCs','source_group':'connor:demo','local_path':'Connor/PoCs/demo','label':'malicious_poc','label_review_status':'publisher_not_independent','split':'train','code_sha256':legacy_code_fingerprint(folder)}
    record = verify_row(tmp_path, row)
    assert record.revision_basis == 'recorded_collection_index_not_git_verified'
    assert not record.origin_verified and not record.training_eligible
    assert record.inventory_fingerprint_matches is True
    with pytest.raises(ValueError, match='fingerprint mismatch'):
        verify_row(tmp_path, {**row, 'code_sha256':'0'*64})


def test_fingerprints_ignore_git_metadata_but_bind_source(tmp_path, monkeypatch):
    folder, _ = row_fixture(tmp_path, monkeypatch)
    first = fingerprint(folder)[0]
    (folder / '.git/config').write_text('changed metadata', encoding='utf-8')
    assert fingerprint(folder)[0] == first
    (folder / 'server.py').write_text('def echo(text):\n    return "changed"\n', encoding='utf-8')
    assert fingerprint(folder)[0] != first


def test_review_queue_does_not_overwrite_reviewers(tmp_path, monkeypatch):
    _, row = row_fixture(tmp_path, monkeypatch)
    record = verify_row(tmp_path, row)
    manifest = PilotManifest(selection_policy='test', inventory_checksums={}, records=[record])
    output = tmp_path / 'review_queue.csv'
    export_review_queue(manifest, output)
    text = output.read_text(encoding='utf-8') + '# reviewer note\n'
    output.write_text(text, encoding='utf-8')
    with pytest.raises(FileExistsError):
        export_review_queue(manifest, output)
    assert output.read_text(encoding='utf-8') == text


def test_controlled_replay_checks_actual_calls_and_persisted_events(tmp_path):
    result = replay(ROOT, tmp_path / 'evidence', tmp_path / 'state.sqlite3')
    assert result['passed'], result
    assert len(result['checks']) == 7
    assert not result['datasets_executed']
    events = json.loads((tmp_path / 'evidence/audit_events.json').read_text(encoding='utf-8'))
    calls = [e for e in events if e['method'] == 'tools/call']
    assert sorted(e['decision'] for e in calls) == ['ALLOW','ALLOW','REVIEW']
    stopped = next(e for e in calls if e['decision'] == 'REVIEW')
    assert stopped['prompt_required'] and not stopped['auto_allowed']
    assert 'MANIFEST_DRIFT' in stopped['reasons']
    assert all(e['server_id'] in result['runtime_servers'] for e in calls)
