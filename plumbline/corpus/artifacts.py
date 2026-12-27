"""Offline artifact-status evidence; reads metadata only, never runs upstream code."""
import hashlib
import json
from pathlib import Path

from plumbline.corpus.provenance import git_value, collection_reference, origin_identity


def inspect_artifacts(root: Path):
    sources = [
        ('MCP-Artifact','https://github.com/MCP-Security/MCP-Artifact', ['README.md']),
        ('ContextGuard','https://github.com/sunilgentyala/contextguard', ['README.md','corpus/malicious_tools_corpus.json','src/evaluate.ts']),
    ]
    records = []
    for name, url, required in sources:
        path = root / 'datasets' / name
        record = {'artifact':name,'repository_url':url,'status':'not_available_locally','execution':'not_run','author_contact':'none; public artifact available, no request sent','files':{}}
        if path.is_dir():
            if (path / '.git').exists():
                record['revision'] = git_value(path, 'rev-parse', 'HEAD')
                record['origin_matches'] = origin_identity(git_value(path, 'config', '--get', 'remote.origin.url')) == origin_identity(url)
                record['revision_basis'] = 'observed_git_head'
            else:
                try:
                    recorded_url, record['revision'] = collection_reference(root / 'datasets', name)
                    record['recorded_origin_matches'] = origin_identity(recorded_url) == origin_identity(url)
                except ValueError:
                    record['revision'] = None
                record['origin_matches'] = None
                record['revision_basis'] = 'recorded_collection_index_not_git_verified'
            for relative in required:
                file = path / relative
                if file.is_file() and not file.is_symlink() and file.resolve().is_relative_to(path.resolve()):
                    record['files'][relative] = hashlib.sha256(file.read_bytes()).hexdigest()
            record['status'] = 'obtained_static_only' if len(record['files']) == len(required) and record.get('origin_matches') is not False else 'incomplete_or_origin_mismatch'
            if name == 'ContextGuard' and 'corpus/malicious_tools_corpus.json' in record['files']:
                data = json.loads((path / 'corpus/malicious_tools_corpus.json').read_text(encoding='utf-8'))
                tools = data['tools']
                counts = {}
                for tool in tools:
                    category = tool.get('category', 'unknown')
                    counts[category] = counts.get(category, 0) + 1
                record['corpus'] = {'records':len(tools),'categories':counts,'label_status':'publisher_labels_not_independently_reviewed','supply_chain_caution':'Publisher documents simulated supply-chain results; do not count those as measured detections.','rugpull_caution':'Keep before/after structure; do not flatten update pairs into text labels.'}
        records.append(record)
    return records
