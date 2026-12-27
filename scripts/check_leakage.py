"""Check that no family is on both sides of a split, in the pair lists and in the pilot manifest if it was built."""
import json
import sys
from pathlib import Path

from plumbline.corpus.pairs import check_pairs, load_pairs
from plumbline.corpus.pilot import check_leakage

manifest = Path(__file__).resolve().parents[1] / "plumbline" / "corpus" / "manifest.json"
pairs = load_pairs()
try:
    check_pairs(pairs)
    records = json.loads(manifest.read_text(encoding="utf-8"))["records"] if manifest.is_file() else []
    check_leakage(records)
except ValueError as error:
    sys.exit(f"Leakage or inconsistent labels:\n{error}")
print(f"No family crosses the splits in {len(pairs)} version pairs")
print(f"No source-group leakage across splits in {len(records)} pilot records" if records else "No pilot manifest (build it with scripts/build_pilot.py)")
