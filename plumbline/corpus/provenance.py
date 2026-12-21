"""Offline provenance checks without importing or running dataset source code."""
import hashlib
import json
import os
import re
import subprocess
from urllib.parse import urlsplit
from pathlib import Path

from plumbline.corpus.contracts import PilotManifest, PilotRecord
from plumbline.corpus.pilot import check_leakage, select_diverse

SKIP = {'.git', '.venv', 'venv', 'node_modules', '__pycache__', '.plumbline', 'dist', 'build'}
SOURCE_SUFFIXES = {'.py', '.ts', '.js', '.mjs', '.json', '.yaml', '.yml', '.toml', '.txt', '.md'}
PUBLISHERS = {'Connor': 'https://github.com/yiheng98/Connor', 'Pluto-Visibility': 'https://github.com/plutosecurity/pluto-mcp-visibility-bench'}


def origin_identity(url: str):
    if url.startswith('git@') and ':' in url:
        authority, path = url.split(':', 1)
        url = 'ssh://' + authority + '/' + path
    parsed = urlsplit(url)
    if not parsed.hostname or parsed.scheme not in {'ssh','https','http','git'}:
        raise ValueError('Unsupported Git origin format')
    return parsed.hostname.lower(), parsed.path.strip('/').removesuffix('.git').lower()


def fingerprint(path: Path):
    digest = hashlib.sha256()
    count = 0
    for current, dirs, files in os.walk(path, followlinks=False):
        dirs[:] = sorted(d for d in dirs if d not in SKIP and not (Path(current) / d).is_symlink())
        for name in sorted(files):
            file = Path(current) / name
            if file.is_symlink() or file.suffix.lower() not in SOURCE_SUFFIXES:
                continue
            data = file.read_bytes()
            # Length framing prevents path/content boundary ambiguity.
            relative = file.relative_to(path).as_posix().encode()
            digest.update(len(relative).to_bytes(8, 'big'))
            digest.update(relative)
            digest.update(len(data).to_bytes(8, 'big'))
            digest.update(data)
            count += 1
    if not count:
        raise ValueError(f'No source/configuration text found at {path}')
    return digest.hexdigest(), count


def git_value(path: Path, *args):
    result = subprocess.run(['git', '-C', str(path), *args], capture_output=True, text=True, timeout=10, check=True)
    return result.stdout.strip()


def collection_reference(dataset_root: Path, folder: str):
    index = dataset_root / 'README.md'
    if index.is_file():
        for line in index.read_text(encoding='utf-8').splitlines():
            cells = [cell.strip() for cell in line.strip().strip('|').split('|')]
            if len(cells) == 4 and f'](./{folder}/)' in cells[1]:
                revision = cells[3].strip('` ')
                if re.fullmatch('[0-9a-f]{40,64}', revision):
                    return cells[2], revision
    raise ValueError(f'No recorded collection revision for {folder}')


def legacy_code_fingerprint(path: Path):
    """Reproduce the curator's existing code_sha256 algorithm, without import."""
    digest = hashlib.sha256()
    suffixes = {'.py','.js','.mjs','.cjs','.ts','.tsx'}
    for file in sorted(p for p in path.rglob('*') if p.is_file() and (p.suffix.lower() in suffixes or p.name == 'package.json')):
        if file.is_symlink() or not file.resolve().is_relative_to(path.resolve()):
            raise ValueError('Symlink in inventory code fingerprint')
        digest.update(file.relative_to(path).as_posix().encode())
        digest.update(file.read_bytes())
    return digest.hexdigest()


def verify_row(root: Path, row: dict) -> PilotRecord:
    dataset_root = (root / 'datasets').resolve()
    relative = Path(row['local_path'])
    if relative.is_absolute() or '..' in relative.parts:
        raise ValueError('Dataset path must be relative and cannot contain traversal')
    path = dataset_root / relative
    if not path.resolve().is_relative_to(dataset_root) or not path.is_dir():
        raise ValueError(f"Missing or escaped dataset path: {row['sample_id']}")
    if any(p.is_symlink() for p in [path, *list(path.parents)[:len(relative.parts)]]):
        raise ValueError('Dataset path contains a symbolic link')
    repo = path
    while repo != dataset_root and not (repo / '.git').exists():
        repo = repo.parent
    origin_verified = repo != dataset_root
    if origin_verified:
        revision = git_value(repo, 'rev-parse', 'HEAD')
        actual_url = git_value(repo, 'config', '--get', 'remote.origin.url')
    else:
        repo = dataset_root / relative.parts[0]
        actual_url, revision = collection_reference(dataset_root, relative.parts[0])
    expected = row.get('head_commit') or None
    if expected and revision != expected:
        raise ValueError(f"Revision mismatch for {row['sample_id']}")
    url = row.get('repository_url') or PUBLISHERS.get(relative.parts[0])
    if not url:
        raise ValueError(f"Missing publisher URL: {row['sample_id']}")
    if origin_identity(actual_url) != origin_identity(url):
        raise ValueError(f"Origin URL mismatch for {row['sample_id']}")
    claimed_license = row.get('license_file')
    license_path = repo / claimed_license if claimed_license else next((repo / n for n in ['LICENSE', 'LICENSE.md', 'LICENSE.txt', 'COPYING'] if (repo / n).is_file()), None)
    if license_path and (not license_path.resolve().is_relative_to(repo.resolve()) or not license_path.is_file()):
        raise ValueError('Missing or escaped license path')
    digest, count = fingerprint(path)
    inventory_match = None
    if row.get('code_sha256'):
        inventory_match = legacy_code_fingerprint(path) == row['code_sha256']
        if not inventory_match:
            raise ValueError(f"Curated code fingerprint mismatch for {row['sample_id']}")
    return PilotRecord(sample_id=row['sample_id'], source_dataset=row['source_dataset'], source_group=row['source_group'], family_id=row['source_group'], local_path=relative.as_posix(), repository_url=url, revision=revision, revision_basis='observed_git_head' if origin_verified else 'recorded_collection_index_not_git_verified', origin_verified=origin_verified, expected_revision=expected, revision_matches_inventory=True if expected and origin_verified else None, content_sha256=digest, source_file_count=count, inventory_fingerprint_matches=inventory_match, label=row['label'], label_review_status=row['label_review_status'], split=row['split'], attack_family=row.get('attack_family') or None, license_file=license_path.relative_to(repo).as_posix() if license_path else None, license_status='file_present_terms_not_reviewed' if license_path else 'not_established')


def prepare(root: Path, output: Path):
    import csv
    records, inventories = [], {}
    collection_index = root / 'datasets/README.md'
    if collection_index.exists():
        inventories['collection_index'] = hashlib.sha256(collection_index.read_bytes()).hexdigest()
    for filename, count in [('benign_corpus_candidates.csv', 30), ('malicious_corpus.csv', 15)]:
        file = root / 'datasets/curated' / filename
        inventories[filename] = hashlib.sha256(file.read_bytes()).hexdigest()
        with file.open(newline='', encoding='utf-8-sig') as handle:
            rows = list(csv.DictReader(handle))
        check_leakage(rows)
        expected_label = 'benign_candidate' if count == 30 else 'malicious_poc'
        if any(row.get('label') != expected_label for row in rows):
            raise ValueError(f'Unexpected label in {filename}')
        for row in select_diverse(rows, count):
            records.append(verify_row(root, row))
    check_leakage([r.model_dump() for r in records])
    manifest = PilotManifest(selection_policy='Deterministic round-robin over sorted source groups; existing splits preserved', inventory_checksums=inventories, records=records)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(manifest.model_dump_json(indent=2), encoding='utf-8')
    return manifest


def export_review_queue(manifest: PilotManifest, output: Path):
    import csv
    fields = ['sample_id','family_id','revision','content_sha256','publisher_label','reviewer_a','label_a','reviewer_b','label_b','adjudicated_label','notes']
    if output.exists():
        raise FileExistsError('Review queue exists; preserving human annotations. Use a new output path.')
    with output.open('w', newline='', encoding='utf-8') as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for record in manifest.records:
            writer.writerow({'sample_id':record.sample_id,'family_id':record.family_id,'revision':record.revision,'content_sha256':record.content_sha256,'publisher_label':record.label})


def load(manifest_path: Path, split: str | None = None):
    manifest = PilotManifest.model_validate_json(manifest_path.read_text(encoding='utf-8'))
    check_leakage([r.model_dump() for r in manifest.records])
    if split is not None and split not in {'train','validation','calibration','test'}:
        raise ValueError('Unknown split')
    return [r for r in manifest.records if split is None or r.split == split]
