"""Versioned provisional corpus access; no dataset source is executed."""
from pathlib import Path


def load(split=None, manifest_path=Path('.plumbline/review1/dilli/pilot_manifest.json')):
    from plumbline.corpus.provenance import load as load_manifest
    return load_manifest(Path(manifest_path), split)
