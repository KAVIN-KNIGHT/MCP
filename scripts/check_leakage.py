import json
from pathlib import Path

from plumbline.corpus.pilot import check_leakage

manifest = Path(__file__).resolve().parents[1] / "plumbline" / "corpus" / "manifest.json"
records = json.loads(manifest.read_text(encoding="utf-8"))["records"]
check_leakage(records)
print(f"No source-group leakage across splits in {len(records)} pilot records")
