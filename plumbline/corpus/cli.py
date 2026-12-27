"""Look at the research corpus from the command line: `python -m plumbline.corpus.cli --help`."""
import concurrent.futures
import difflib
from collections import Counter, defaultdict
from pathlib import Path

import typer

from plumbline.common.schemas import SourceRef, VersionPair
from plumbline.corpus.archives import ROOT, ArchiveError
from plumbline.corpus.gitread import is_mark
from plumbline.corpus.pairs import default_datasets, fixture_pair, load_pairs, load_revision_pairs, materialize, pair_problems, revision_prereviews
from plumbline.corpus.servers import ServerRecord, load_servers, server_files

app = typer.Typer(no_args_is_help=True, help="Version pairs and labelled servers used for development and evaluation.")
SPLIT = typer.Option(None, help="development or heldout. Default: both.")
DATASETS = typer.Option(None, help="Research data. Default: PLUMBLINE_DATASETS, ./datasets or ~/Downloads/datasets.")
WORKERS = 4                 # few connections at a time, to be polite to PyPI and GitHub


def _table(rows: list[tuple]) -> None:
    widths = [max(len(str(row[column])) for row in rows) for column in range(len(rows[0]))]
    for row in rows:
        typer.echo("  " + "  ".join(str(cell).ljust(width) for cell, width in zip(row, widths)).rstrip())


def _curated(datasets: Path | None) -> Path | None:
    folder = Path(datasets or default_datasets())
    if (folder / "curated").is_dir():
        return folder
    typer.echo(f"\nNo research data at {folder}: servers and revision pairs are left out.")
    return None


# ---------------------------------------------------------------- summary

@app.command()
def summary(split: str = SPLIT, datasets: Path = DATASETS):
    """Counts and label states, exactly as recorded."""
    pairs = load_pairs(split=split)
    typer.echo("Version pairs in the lists")
    rows = [("split", "group", "pairs", "families", "risky", "harmless", "undecided", "label status")]
    for key in dict.fromkeys((pair.split, pair.group) for pair in pairs):
        group = [pair for pair in pairs if (pair.split, pair.group) == key]
        labels = Counter(pair.risky for pair in group)
        status = ", ".join(f"{name} {count}" for name, count in Counter(pair.label_status for pair in group).items())
        rows.append((*key, len(group), len({pair.family for pair in group}), labels[True], labels[False], labels[None], status))
    _table(rows)
    typer.echo(f"  {len(pairs)} pairs. Signed off by a person: {sum(pair.human_signoff for pair in pairs)}.")

    datasets = _curated(datasets)
    if datasets is None:
        return
    if split in (None, "development"):
        revisions = load_revision_pairs(datasets)
        reviews = revision_prereviews(datasets)
        outcomes = Counter(reviews.get(pair.pair_id.removeprefix("revision-"), {}).get("outcome", "none") for pair in revisions)
        typer.echo("\nRevision pairs in the local clones (development, not in the lists)")
        typer.echo(f"  {len(revisions)} pairs, {len({pair.family for pair in revisions})} families, all unlabelled.")
        typer.echo("  Automatic pre-review, not a label: " + ", ".join(f"{name} {count}" for name, count in outcomes.most_common()) + ".")
    typer.echo("\nServers")
    servers = load_servers(datasets, third_party=True, copies=True)
    rows = [("collection", "label", "label status", "split", "servers", "families", "in Python")]
    for key in dict.fromkeys((server.collection, server.label, server.label_status, server.split) for server in servers):
        group = [server for server in servers if (server.collection, server.label, server.label_status, server.split) == key]
        rows.append((*key, len(group), len({server.family for server in group}), sum(server.language == "Python" for server in group)))
    _table(rows)
    typer.echo(f"  {len(servers)} servers, {sum(bool(server.copy_of) for server in servers)} of them a copy of another one. No label was checked by a person.")


# ---------------------------------------------------------------- check

@app.command()
def check(split: str = SPLIT, datasets: Path = DATASETS,
          code: bool = typer.Option(False, help="Also read the code of every pair and server from the cache and the local clones.")):
    """Look for families in two splits, repeated ids, missing fixtures and inconsistent labels."""
    pairs = load_pairs(split=split)
    problems = pair_problems(pairs)
    folder = _curated(datasets)
    if folder and split in (None, "development"):
        revisions = load_revision_pairs(folder)
        problems += [problem for problem in pair_problems(pairs + revisions) if problem not in problems]
        servers = load_servers(folder, third_party=True)
        problems += _crossing_servers(servers)
        if code:
            problems += _revision_problems(revisions, folder) + _same_code(servers)
    if code:
        problems += [error for pair in pairs if (error := _error(pair))]
    for problem in problems:
        typer.echo(f"PROBLEM  {_printable(problem)}")
    typer.echo(f"{len(pairs)} listed pairs checked, {len(problems)} problems")
    raise typer.Exit(1 if problems else 0)


def _crossing_servers(servers: list[ServerRecord]) -> list[str]:
    families = defaultdict(set)
    for server in servers:
        families[server.family.lower()].add(server.split)
    return [f"server family {name!r} is in {sorted(splits)}" for name, splits in families.items() if len(splits) > 1]


def _revision_problems(revisions: list[VersionPair], datasets: Path) -> list[str]:
    """Say how much of the revision pairs the local clones hold. Only code that cannot be read is a problem."""
    def state(pair: VersionPair) -> str:
        try:
            approved, update = materialize(pair, datasets=datasets, mark_missing=True)
        except (ArchiveError, OSError) as error:
            return f"{pair.pair_id}: {error}"
        if not any(path.endswith(".py") for path in approved):
            return "start from a commit without Python code"
        return "lack a dependency file (use mark_missing)" if any(map(is_mark, [*approved.values(), *update.values()])) else "are complete"

    with concurrent.futures.ThreadPoolExecutor(2 * WORKERS) as pool:
        states = Counter(pool.map(state, revisions))
    problems = [name for name in states if name.startswith("revision-")]
    typer.echo(f"{len(revisions)} revision pairs: " + ", ".join(f"{count} {name}" for name, count in states.most_common() if name not in problems))
    return problems


def _error(pair: VersionPair) -> str | None:
    try:
        approved, update = materialize(pair, offline=True)
    except (ArchiveError, ValueError, OSError) as error:
        return f"{pair.pair_id}: {error}"
    if approved == update:
        return f"{pair.pair_id}: both versions have the same source text"
    return None if any(path.endswith(".py") for path in approved) else f"{pair.pair_id}: no Python code in the approved version"


def _same_code(servers: list[ServerRecord]) -> list[str]:
    """Servers of different families with the same Python files: one would leak into the split of the other."""
    with concurrent.futures.ThreadPoolExecutor(2 * WORKERS) as pool:
        files = list(pool.map(server_files, servers))
    found = defaultdict(list)
    for server, texts in zip(servers, files):
        python = tuple(sorted(text for path, text in texts.items() if path.endswith(".py") and text.strip()))
        if python:
            found[python].append(server)
    typer.echo(f"{len(servers)} servers read, {sum(map(len, found.values()))} of them with Python code")
    return [f"{same[0].server_id} and {same[1].server_id} have the same code" for same in found.values() if len({server.family for server in same}) > 1]


# ---------------------------------------------------------------- fetch and show

@app.command()
def fetch(split: str = SPLIT):
    """Fill the cache with every package and published edit in the lists. Local clones are never fetched."""
    pairs = [pair for pair in load_pairs(split=split) if pair.approved.kind in ("pypi", "published_edit", "github_release")]
    # The published edits share a few downloads, so they are loaded one after another.
    jobs = [[pair] for pair in pairs if pair.approved.kind != "published_edit"] + [[pair for pair in pairs if pair.approved.kind == "published_edit"]]
    with concurrent.futures.ThreadPoolExecutor(WORKERS) as pool:
        failures = [failure for failures in pool.map(_fetch, jobs) for failure in failures]
    for failure in failures:
        typer.echo(f"FAILED  {_printable(failure)}")
    typer.echo(f"{len(pairs) - len(failures)} of {len(pairs)} pairs are in the cache")
    raise typer.Exit(1 if failures else 0)


def _fetch(pairs: list[VersionPair]) -> list[str]:
    failures = []
    for pair in pairs:
        try:
            materialize(pair)
        except (ArchiveError, OSError) as error:
            failures.append(f"{pair.pair_id}: {error}")
    return failures


@app.command()
def show(pair_id: str, context: int = typer.Option(3, help="Unchanged lines around a change."),
         files_only: bool = typer.Option(False, help="Only list the changed files."),
         offline: bool = typer.Option(False, help="Use the cache only."), datasets: Path = DATASETS):
    """What is recorded about a pair, and the difference between its two versions."""
    pair = next((pair for pair in load_pairs() if pair.pair_id == pair_id), None)
    if pair is None and pair_id.startswith("revision-"):
        pair = next((pair for pair in load_revision_pairs(datasets) if pair.pair_id == pair_id), None)
    if pair is None:
        typer.echo(f"No pair {pair_id!r}. The lists are in plumbline/corpus/data.", err=True)
        raise typer.Exit(2)
    for name, value in _facts(pair).items():
        if value:
            typer.echo(f"{name}: {_printable(value)}")
    approved, update = materialize(pair, datasets=datasets, offline=offline, mark_missing=True)
    for path in sorted(set(approved) | set(update)):
        before, after = approved.get(path), update.get(path)
        if before == after:
            continue
        lines = list(difflib.unified_diff((before or "").splitlines(), (after or "").splitlines(),
                                          f"approved/{path}", f"update/{path}", lineterm="", n=max(0, context)))
        added, removed = (sum(line.startswith(sign) for line in lines[2:]) for sign in "+-")
        state = "new file" if before is None else "file removed" if after is None else "changed"
        typer.echo(f"\n{_printable(path)}: {state}, {added} lines added, {removed} removed")
        if not files_only:
            typer.echo("\n".join(_printable(line) for line in lines))


def _facts(pair: VersionPair) -> dict[str, str]:
    label = {True: "risky", False: "harmless", None: "not decided"}[pair.risky]
    facts = {
        "Pair": f"{pair.pair_id} ({pair.group}, {pair.split}, family {pair.family})",
        "Approved": _ref(pair.approved), "Update": _ref(pair.update),
        "Label": f"{label}; {pair.label_status}; {'signed off by a person' if pair.human_signoff else 'no human sign-off'}",
        "Change": pair.change_type, "Affected tools": ", ".join(pair.affected_tools), "Affected arguments": ", ".join(pair.affected_arguments),
        "Source": pair.label_source, "Notes": pair.notes,
    }
    if pair.approved.kind == "fixture" and (ROOT / pair.label_source).is_file():
        _, specification = fixture_pair(ROOT / pair.label_source)
        facts |= {"What changed": specification.get("change", ""), "Why": specification.get("reason", "")}
    return facts


def _ref(ref: SourceRef) -> str:
    return " ".join(part for part in (ref.kind, ref.location, ref.version, ref.side) if part)


def _printable(text: str) -> str:
    """Untrusted text without control characters, which could change what the terminal shows."""
    return "".join(char if char.isprintable() or char == "\t" else f"\\x{ord(char):02x}" for char in text)


if __name__ == "__main__":
    app()
