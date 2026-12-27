"""`plumbline eval`: run the experiments. Results go to reports/, one JSON file per experiment."""
from collections.abc import Callable
from pathlib import Path

import typer

from plumbline.evalkit.results import REPORTS

app = typer.Typer(no_args_is_help=True, add_completion=False, help="Run the experiments. Each writes one JSON file to reports/; `report` turns them into one summary.")

Jobs = typer.Option(None, "--jobs", "-j", min=1, help="Processes to use. The result does not depend on it.")
Store = typer.Option("sqlite", help="sqlite, as in normal use, or memory.")
Scorer = typer.Option("shipped", help="shipped: the text model of this checkout. rules: the fixed rules only.")
Folder = typer.Option(REPORTS, help="Folder for the results.")


def measured(file: str, folder: Path, experiment: Callable[[Path], dict]) -> dict:
    """Run one experiment, then print its main sentences. A refusal is one sentence, not a traceback."""
    from plumbline.evalkit.report import describe
    out = folder / file
    try:
        data = experiment(out)
    except (ValueError, RuntimeError, OSError) as problem:
        typer.echo(f"Error: {problem}", err=True)
        raise typer.Exit(2) from None
    for line in describe(file, data):
        typer.echo(line)
    typer.echo(f"Written to {out}")
    return data


@app.command()
def e8(store: str = Store, scorer: str = Scorer, jobs: int = Jobs, folder: Path = Folder):
    """Runtime sessions: no protection, always prompt, and Plumbline, on harmless local servers."""
    from plumbline.evalkit import e8_runtime
    measured("e8_runtime.json", folder, lambda out: e8_runtime.run(store=store, scorer=scorer, jobs=jobs, out=out))


@app.command()
def e9(
    split: str = typer.Option("development", help="development, or heldout once the rules are frozen."),
    confirm_frozen: bool = typer.Option(False, "--confirm-frozen", help="Held-out only: plumbline/static and plumbline/update will not change because of the result."),
    repeat_reason: str = typer.Option("", help="Held-out only: why the set is used again. Becomes part of the result."),
    offline: bool = typer.Option(False, "--offline", help="Use packages from the cache only."),
    jobs: int = Jobs, folder: Path = Folder,
):
    """Main experiment: compare approved versions with updates."""
    from plumbline.evalkit import e9_updates
    if split not in ("development", "heldout"):
        raise typer.BadParameter("use development or heldout", param_hint="--split")
    measured(f"e9_{split}.json", folder, lambda out: e9_updates.run(split, confirm_frozen=confirm_frozen, repeat_reason=repeat_reason, offline=offline, jobs=jobs, out=out))


@app.command()
def e10(store: str = Store, scorer: str = Scorer, jobs: int = Jobs, folder: Path = Folder):
    """Optional: chains of allowed calls, with session correlation off and on."""
    from plumbline.evalkit import e10_correlation
    measured("e10_correlation.json", folder, lambda out: e10_correlation.run(store=store, scorer=scorer, jobs=jobs, out=out))


@app.command()
def latency(calls: int = typer.Option(10_000, min=100, help="Calls per arm."), store: str = Store, folder: Path = Folder):
    """Added time per call, memory of the proxy, and scan time. Close other programs first."""
    from plumbline.evalkit import latency as benchmark
    measured("latency.json", folder, lambda out: benchmark.run(calls=calls, store=store, out=out))


@app.command()
def static(labels: Path = typer.Argument(..., exists=True, dir_okay=False, help="JSON file with labelled tools."), folder: Path = Folder):
    """Compare the scanner with labelled tools."""
    from plumbline.evalkit import static_eval
    measured("static_eval.json", folder, lambda out: static_eval.run(labels, out=out))


@app.command()
def report(folder: Path = Folder):
    """Write SUMMARY.md and summary.json from the results that exist. Missing experiments are listed as missing."""
    from plumbline.evalkit import report as summary
    data = summary.run(folder)
    for key, item in data["experiments"].items():
        typer.echo(f"{key}: {item['status']}")
    typer.echo(f"Written to {folder / 'SUMMARY.md'}")


@app.command(name="all")
def everything(offline: bool = typer.Option(False, "--offline", help="Use packages from the cache only."), labels: Path = typer.Option(None, exists=True, dir_okay=False, help="Labelled tools for the scanner check."),
               jobs: int = Jobs, folder: Path = Folder):
    """Every experiment that may be repeated, then the summary. The held-out pairs are never used here."""
    steps = [lambda: latency(10_000, "sqlite", folder), lambda: e9("development", False, "", offline, jobs, folder), lambda: e8("sqlite", "shipped", jobs, folder), lambda: e10("sqlite", "shipped", jobs, folder)]
    if labels:
        steps.append(lambda: static(labels, folder))
    failed = 0
    for step in steps:
        try:
            step()
        except typer.Exit:
            failed += 1             # said already; the summary lists what is missing
        typer.echo("")
    report(folder)
    if failed:
        raise typer.Exit(1)


if __name__ == "__main__":
    app()
