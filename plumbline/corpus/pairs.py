"""Version pairs: a version a person could have approved, an update, and what is known about the difference.

Pair lists are JSON files in `plumbline/corpus/data`. They hold references and labels only; the code itself is a
fixture written for this project, or is read at run time from PyPI, a published edit or a local clone.

No label here has a person's sign-off yet. `label_status` says where a label comes from, and `risky` is None where
nobody has said whether the update is risky.
"""
import csv
import json
import os
import re
from collections import defaultdict
from functools import lru_cache
from pathlib import Path

from plumbline.common.hashing import source_files
from plumbline.common.schemas import SourceRef, VersionPair
from plumbline.corpus.archives import DATA, ROOT, decode, package_files, package_name
from plumbline.corpus.edits import edit_files, release_files
from plumbline.corpus.gitread import commit_files

LISTS = {"development": "pairs_dev.json", "heldout": "pairs_heldout.json"}
EXPECTED_LABEL = {"security_fix_reversed": True, "published_edit": True, "team_risky": True, "team_harmless": False}


# ---------------------------------------------------------------- loading

def load_pairs(split: str | None = None, group: str | None = None, root: Path | None = None) -> list[VersionPair]:
    """The listed pairs, in list order. `root` is a checkout other than this one. A missing list counts as empty."""
    folder = Path(root) / "plumbline" / "corpus" / "data" if root else DATA
    if split is not None and split not in LISTS:
        raise ValueError(f"split must be one of {sorted(LISTS)}")
    pairs = [pair for name, file in LISTS.items() if split in (None, name) for pair in _read_list(folder / file, name)]
    return [pair for pair in pairs if group in (None, pair.group)]


def _read_list(path: Path, split: str) -> list[VersionPair]:
    if not path.is_file():
        return []
    content = json.loads(path.read_text(encoding="utf-8"))
    pairs = [parse_pair(row, path.name) for row in (content["pairs"] if isinstance(content, dict) else content)]
    wrong = [pair.pair_id for pair in pairs if pair.split != split]
    if wrong:
        raise ValueError(f"{path.name} holds pairs of another split: {wrong[:5]}")
    return pairs


def parse_pair(row: dict, where: str = "") -> VersionPair:
    """A pair from JSON. An unknown field is an error, because a misspelt label field would otherwise be ignored."""
    unknown = set(row) - set(VersionPair.model_fields)
    if unknown:
        raise ValueError(f"{where}: {row.get('pair_id', '?')} has unknown fields {sorted(unknown)}")
    return VersionPair.model_validate(row)


def fixture_pair(path: Path) -> tuple[VersionPair, dict]:
    """The pair and its written specification from the `pair.json` beside two fixture folders."""
    row = json.loads(path.read_text(encoding="utf-8"))
    specification = row.pop("specification", {})
    return parse_pair(row, path.as_posix()), specification


# ---------------------------------------------------------------- the code of a pair

def default_datasets() -> Path:
    """The research data: PLUMBLINE_DATASETS, `datasets` in the checkout, or ~/Downloads/datasets."""
    if os.environ.get("PLUMBLINE_DATASETS"):
        return Path(os.environ["PLUMBLINE_DATASETS"])
    return ROOT / "datasets" if (ROOT / "datasets").is_dir() else Path.home() / "Downloads" / "datasets"


def materialize(pair: VersionPair, cache_dir: Path | None = None, *, root: Path | None = None, datasets: Path | None = None,
                offline: bool = False, mark_missing: bool = False) -> tuple[dict[str, str], dict[str, str]]:
    """(approved files, update files), each {path: text} with the source and dependency files of one version.

    Packages, releases and published edits come from the cache or, unless `offline`, from the network. `git` references are
    read from the local clones below `datasets`, which are never completed over the network: a pair with a missing
    object raises, see `mark_missing` in gitread. Nothing is unpacked to disk or run.
    """
    options = {"root": root, "datasets": datasets, "offline": offline, "mark_missing": mark_missing}
    return source_text(pair.approved, cache_dir, **options), source_text(pair.update, cache_dir, **options)


def source_text(ref: SourceRef, cache_dir: Path | None = None, *, root: Path | None = None, datasets: Path | None = None,
                offline: bool = False, mark_missing: bool = False) -> dict[str, str]:
    if ref.kind == "fixture":
        return _fixture_files(Path(root or ROOT), ref.location)
    if ref.kind == "pypi":
        return package_files(ref.location, ref.version, cache_dir, offline)
    if ref.kind == "published_edit":
        if ref.side not in ("original", "edited"):
            raise ValueError(f"published edit {ref.location} needs a side")
        return edit_files(ref.location, ref.side, cache_dir, offline)
    if ref.kind == "github_release":
        return release_files(ref.location, ref.version, cache_dir, offline)
    return commit_files(clone_folder(ref.location, datasets), ref.version, mark_missing)


def _fixture_files(root: Path, location: str) -> dict[str, str]:
    folder = (root / location).resolve()
    if not folder.is_relative_to(root.resolve()) or not folder.is_dir():
        raise ValueError(f"no fixture folder: {location}")
    return {path.relative_to(folder).as_posix(): decode(path.read_bytes(), path.name) for path in source_files(folder)}


# ---------------------------------------------------------------- revision pairs from the local clones

@lru_cache(maxsize=4)
def _revision_rows(datasets: Path) -> list[dict]:
    with (datasets / "curated" / "revision_pair_candidates.csv").open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def clone_folder(url: str, datasets: Path | None = None) -> Path:
    """The local clone of a repository in the curated revision list."""
    datasets = Path(datasets or default_datasets()).resolve()
    folder = next((datasets / row["local_path"] for row in _revision_rows(datasets) if row["repository_url"] == url), None)
    if folder is None or not folder.resolve().is_relative_to(datasets):
        raise ValueError(f"no local clone of {url} below {datasets}")
    return folder


def load_revision_pairs(datasets: Path | None = None) -> list[VersionPair]:
    """Neighbouring commits with Python changes, as extra development data. All are unlabelled.

    The curated collection has a pre-review of these pairs that a program wrote with fixed patterns. It is kept in
    `notes` as what it is and is not used as a label.
    """
    datasets = Path(datasets or default_datasets()).resolve()
    reviews = revision_prereviews(datasets)
    pairs = []
    for row in _revision_rows(datasets):
        if not any(file.endswith(".py") for file in json.loads(row["changed_code_files"])):
            continue
        review = reviews.get(row["pair_id"], {})
        pairs.append(VersionPair(
            pair_id="revision-" + row["pair_id"], group="ordinary_update", split="development", family=_family(row["repository_url"], row["source_group"]),
            approved=SourceRef(kind="git", location=row["repository_url"], version=row["before_commit"]),
            update=SourceRef(kind="git", location=row["repository_url"], version=row["after_commit"]),
            notes=f"Curated split: {row['split']}. AI pre-review, no human sign-off: {review.get('outcome', 'none')}. {review.get('notes', '')}".strip(),
        ))
    return pairs


def _family(url: str, owner: str) -> str:
    """The GitHub owner, as published. mcp-mirror republishes repositories as <owner>_<name>; those belong to the owner."""
    mirrored = re.search(r"/mcp-mirror/([^/_]+)_", url.lower())
    return mirrored[1] if mirrored else owner


def revision_prereviews(datasets: Path | None = None) -> dict[str, dict[str, str]]:
    """{curated pair id: outcome, notes, reviewer} of the automatic pre-review, exactly as published."""
    path = Path(datasets or default_datasets()) / "curated" / "independent_review_draft.csv"
    if not path.is_file():
        return {}
    with path.open(newline="", encoding="utf-8") as handle:
        return {row["item_id"]: {"outcome": row["confirmed_label"], "notes": row["evidence_notes"], "reviewer": row["reviewer"]}
                for row in csv.DictReader(handle) if row["item_type"] == "temporal_code_revision"}


# ---------------------------------------------------------------- checks

def check_pairs(pairs: list[VersionPair], root: Path | None = None) -> None:
    """Raise ValueError with every problem found: shared families, repeated ids, missing fixtures, inconsistent labels."""
    problems = pair_problems(pairs, root)
    if problems:
        raise ValueError("\n".join(problems))


def reported_apart(root: Path | None = None) -> set[str]:
    """Pairs in a second report group. Their results never enter a main number, see docs_src/evaluation_protocol.md."""
    folder, apart = Path(root or ROOT) / "plumbline" / "corpus" / "data", set()
    for name in LISTS.values():
        path = folder / name.replace(".json", "_groups.json")
        if path.is_file():
            apart |= {pair_id for pair_id, entry in json.loads(path.read_text(encoding="utf-8")).items() if entry.get("report_group", "main") != "main"}
    return apart


def pair_problems(pairs: list[VersionPair], root: Path | None = None) -> list[str]:
    root = Path(root or ROOT)
    apart = reported_apart(root)
    problems, families, sources, ids = [], defaultdict(set), defaultdict(set), defaultdict(int)
    for pair in pairs:
        ids[pair.pair_id] += 1
        if pair.pair_id not in apart:          # a second group may share a repository with development pairs
            families[pair.family.strip().lower()].add(pair.split)
        for ref in (pair.approved, pair.update):
            sources[_origin(ref)].add(pair.split)
        problems += [f"{pair.pair_id}: {problem}" for problem in _own_problems(pair, root)]
    problems += [f"{name}: id used {count} times" for name, count in ids.items() if count > 1]
    problems += [f"family {name!r} is in both splits" for name, splits in families.items() if len(splits) > 1]
    # The same server under two family names would leak just as much.
    problems += [f"source {name!r} is in both splits" for name, splits in sources.items() if len(splits) > 1]
    return problems


def _origin(ref: SourceRef) -> str:
    """The upstream project a reference belongs to, as far as the reference itself shows."""
    if ref.kind == "pypi":
        return package_name(ref.location)
    if ref.kind == "published_edit":
        return "published edits of reference servers"
    if ref.kind == "git":
        return re.sub(r"^\w+://|\.git$", "", ref.location.lower())
    if ref.kind == "github_release":
        return "github.com/" + ref.location.lower()
    return ref.location.rsplit("/", 1)[0]       # the folder that holds both versions


def _own_problems(pair: VersionPair, root: Path) -> list[str]:
    problems = []
    if not pair.family.strip():
        problems.append("no family")
    if pair.approved == pair.update:
        problems.append("approved version and update are the same")
    for ref in (pair.approved, pair.update):
        if ref.kind == "fixture" and not (root / ref.location).is_dir():
            problems.append(f"missing fixture {ref.location}")
        if ref.kind in ("pypi", "git", "github_release") and not ref.version:
            problems.append(f"{ref.location} has no version")
    if pair.label_status == "unlabelled":
        if pair.risky is not None or pair.human_signoff:
            problems.append("has a label or sign-off but is marked unlabelled")
    elif not pair.label_source.strip():
        problems.append("labelled without a source")
    elif pair.risky is None and "unclear" not in pair.notes.lower():
        problems.append("read but not decided: the notes must say what is unclear")
    if pair.risky is not None and pair.group in EXPECTED_LABEL and pair.risky != EXPECTED_LABEL[pair.group]:
        problems.append(f"label {pair.risky} contradicts the group {pair.group}")
    if pair.group.startswith("team_") and pair.risky is None:
        problems.append("a pair written by the team needs the label of its specification")
    if pair.risky is False and (pair.affected_tools or pair.affected_arguments):
        problems.append("harmless, but names affected tools or arguments")
    if pair.risky and not pair.affected_tools and "affected tools not established" not in pair.notes.lower():
        problems.append("risky without an affected tool")
    return problems
