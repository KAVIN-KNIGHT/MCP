"""Bring a pair list in line with the pairs the team wrote as fixtures.

Each fixtures/pairs/<folder>/<id>/pair.json holds one pair and its written specification. The pair, without the
specification, is copied into the list. Pairs from packages and published edits are edited in the list itself and stay
as they are. Usage: python scripts/build_pairs.py [development|heldout]
"""
import json
import sys

from plumbline.corpus.archives import DATA, ROOT
from plumbline.corpus.pairs import LISTS, check_pairs, fixture_pair, load_pairs

FOLDERS = {"development": "dev", "heldout": "heldout"}
ORDER = ["security_fix_reversed", "published_edit", "team_risky", "team_harmless", "ordinary_update"]
NOTE = "No label in this list has a person's sign-off."

split = sys.argv[1] if len(sys.argv) > 1 else "development"
path = DATA / LISTS[split]
content = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {"schema_version": "1.0", "split": split, "note": NOTE}
others = [pair for pair in load_pairs(split=split) if pair.approved.kind != "fixture"]
written = [fixture_pair(file)[0] for file in sorted((ROOT / "fixtures" / "pairs" / FOLDERS[split]).glob("*/pair.json"))]
pairs = sorted(others + written, key=lambda pair: ORDER.index(pair.group))
check_pairs(pairs)
content["pairs"] = [pair.model_dump() for pair in pairs]
path.write_text(json.dumps(content, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
print(f"{path.name}: {len(others)} pairs from other sources, {len(written)} written by the team")
