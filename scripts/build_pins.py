"""Record the exact file behind every package and published edit in the pair lists.

PyPI lets an author add another file to an old release, and GitHub may compress an archive differently, so a pair
could silently change. Existing pins are never replaced: a mismatch is an error to look at, not to overwrite.
Needs the network. Usage: python scripts/build_pins.py
"""
import concurrent.futures
import json

from plumbline.common.hashing import files_hash
from plumbline.corpus import archives, edits
from plumbline.corpus.pairs import load_pairs

known = archives.pins()
refs = [ref for pair in load_pairs() for ref in (pair.approved, pair.update)]

releases = {archives.release_name(ref.location, ref.version): ref for ref in refs if ref.kind == "pypi"}
missing = {release: ref for release, ref in releases.items() if release not in known.get("pypi", {})}
with concurrent.futures.ThreadPoolExecutor(6) as pool:
    records = pool.map(lambda ref: archives.package_record(ref.location, ref.version), missing.values())
    new_releases = {record["release"]: {"file": record["file"], "sha256": record["sha256"]} for record in records}

sources = dict(known.get("github", {}))
if any(ref.kind == "published_edit" for ref in refs):
    cache = archives.default_cache() / "github"
    edits.published_edits(cache)                    # both calls check an existing pin and fill the cache
    sources.setdefault(edits.pin_name(edits.LAB), archives.read_cache(cache / edits.LAB_CACHE)["digest"])
    for name, source in edits.SERVERS.items():
        sources.setdefault(edits.pin_name(source), files_hash(edits.server_files(name, cache)))

result = {"pypi": dict(sorted({**known.get("pypi", {}), **new_releases}.items())), "github": dict(sorted(sources.items()))}
(archives.DATA / "pins.json").write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8")
print(f"{len(new_releases)} new package pins, {len(result['pypi'])} in all; {len(sources)} GitHub sources")
