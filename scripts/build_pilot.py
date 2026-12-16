from pathlib import Path
from plumbline.corpus.pilot import build, check_leakage

root = Path(__file__).resolve().parents[1]
records = build(root, root / "plumbline" / "corpus" / "manifest.json")
check_leakage(records)
print(f"Pilot manifest: {sum(r['label'] == 'benign_candidate' for r in records)} benign candidates, {sum(r['label'] == 'malicious_poc' for r in records)} malicious PoCs; leakage check passed")
