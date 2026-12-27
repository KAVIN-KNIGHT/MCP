"""Commands for the fusion experiments: python -m plumbline.fusion.cli --help"""
import json
from collections import Counter
from pathlib import Path
from typing import Annotated

import typer

app = typer.Typer(help="Scan the labelled servers once, then compare size, rules and learned fusion (E5-E7).", no_args_is_help=True)

STORE = Path(".plumbline/fusion/evidence.json")
CORPUS = Path(".plumbline/corpus")
REPORT = Path("reports/e5_e7_fusion.json")
Datasets = Annotated[Path, typer.Argument(help="Folder with the downloaded datasets; it is only read")]


@app.command()
def scan(
    datasets: Datasets, store: Path = STORE,
    limit: Annotated[float, typer.Option(help="Seconds allowed for one server; slower ones are reported")] = 60.0,
    workers: Annotated[int, typer.Option(help="Servers scanned at the same time; 0 leaves two cores free")] = 0,
    again: Annotated[bool, typer.Option("--again", help="Scan even if the scanner has not changed")] = False,
):
    """Read and scan every labelled server. The result is reused until the scanner changes."""
    from plumbline.fusion.records import build_evidence

    evidence = build_evidence(datasets, store, limit, workers or None, again)
    for (status, malicious), count in sorted(Counter((server.status, server.malicious) for server in evidence.servers).items()):
        typer.echo(f"{status:16} {'malicious' if malicious else 'benign':10} {count:4}")
    for server in evidence.servers:
        if server.status in ("error", "time limit"):
            typer.echo(f"  {server.server_id}: {server.status}: {server.problem}")
    typer.echo(f"{sum(len(server.tools) for server in evidence.servers)} tools; scanner {evidence.engine}; {store}")


@app.command()
def evaluate(
    datasets: Datasets, store: Path = STORE, corpus: Path = CORPUS, report: Path = REPORT,
    ship: Annotated[bool, typer.Option("--ship", help="Write the learned model if the shipping rule is met")] = False,
):
    """Run E5-E7 on the stored scan. Refuses a scan made by another version of the scanner."""
    from plumbline.corpus.text import mcptox_owners, read_text_corpus
    from plumbline.fusion.experiments import run
    from plumbline.fusion.records import EvidenceSet, engine_digest
    from plumbline.fusion.registry import MODEL_PATH

    evidence = EvidenceSet.model_validate_json(store.read_text(encoding="utf-8"))
    if evidence.engine != engine_digest():
        raise typer.BadParameter("The scanner changed after this scan; run `scan` again")
    texts = read_text_corpus(corpus)
    result = run(evidence, texts.records, texts.details, mcptox_owners(datasets), MODEL_PATH if ship else None)
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    typer.echo(result["reading"] + f"\n\nWrote {report}")


if __name__ == "__main__":
    app()
