"""Commands for the text model: python -m plumbline.ml.cli --help"""
import json
import warnings
from pathlib import Path
from typing import Annotated

import typer

app = typer.Typer(help="Build the text corpus, train the text model, evaluate it, or score one text.", no_args_is_help=True)

WORK = Path(".plumbline")
CORPUS = WORK / "corpus"
CHOICES = WORK / "ml" / "text_choices.json"
VECTORS = WORK / "ml" / "minilm-texts.npz"
REPORT = Path("reports/e1_e4_text.json")


def _model_path() -> Path:
    from plumbline.ml.registry import MODEL_PATH
    return MODEL_PATH


def _embedder(wanted: bool):
    if not wanted:
        return None
    from plumbline.ml.embed import cached_embeddings
    return lambda texts: cached_embeddings(texts, VECTORS, WORK / "models")


@app.command("build-data")
def build_data(
    datasets: Annotated[Path, typer.Argument(help="Folder with the downloaded datasets; it is only read")],
    output: Path = CORPUS,
):
    """Collect, clean, de-duplicate and split the texts."""
    from plumbline.corpus.text import authority_pairs, build_text_corpus, write_text_corpus

    corpus = build_text_corpus(datasets)
    path = write_text_corpus(corpus, output)
    (output / "authority_pairs.json").write_text(json.dumps(authority_pairs(datasets), ensure_ascii=False), encoding="utf-8")
    for row in corpus.report["counts"]:
        typer.echo(f"{row['split']:13} {row['source']:18} {row['label']:10} {row['field']:12} {row['texts']:5} texts {row['families']:4} families  {row['label_status']}")
    typer.echo(f"Wrote {len(corpus.records)} texts to {path}")


@app.command()
def train(corpus: Path = CORPUS, minilm: Annotated[bool, typer.Option(help="Also fit the MiniLM comparison")] = True):
    """Choose settings on train and validation, and write the model file. Does not read the test texts."""
    from plumbline.corpus.text import read_text_corpus
    from plumbline.ml.train_text import train as run

    data = read_text_corpus(corpus)
    choices = run(data.records, data.details, _model_path(), CHOICES, _embedder(minilm))
    for method, settings in choices["chosen"].items():
        result = choices["validation"][method]
        typer.echo(f"{method:10} {'+'.join(settings['blocks'])} {settings['kind']} C={settings['strength']:g}: validation caught {result['caught']}/{result['malicious']}, false alarms {result['false_alarms']}/{result['benign']}, PR-AUC {result['pr_auc']}")
    typer.echo(f"Wrote {_model_path()} ({choices['model']['bytes']:,} bytes, {choices['model']['sha256']})")


@app.command()
def evaluate(
    corpus: Path = CORPUS, report: Path = REPORT,
    minilm: Annotated[bool, typer.Option(help="Include the MiniLM comparison")] = True,
    note: Annotated[str, typer.Option(help="Why the held-out texts are scored; kept in the report")] = "",
):
    """Score the held-out texts. Do this once, after every choice is fixed; each run is logged in the report."""
    from plumbline.corpus.text import read_text_corpus
    from plumbline.ml.evaluate_text import evaluate as run

    pairs = corpus / "authority_pairs.json"
    result = run(read_text_corpus(corpus), json.loads(CHOICES.read_text(encoding="utf-8")), _model_path(), report, _embedder(minilm), json.loads(pairs.read_text(encoding="utf-8")) if pairs.exists() else None, note)
    for method in result["methods"].values():
        test, cross = method["test"], method["cross_source"]
        typer.echo(f"{method['name']:55} test {test['caught']}/{test['malicious']} caught, {test['false_alarms']}/{test['benign']} false alarms | other publishers {cross['caught']}/{cross['malicious']}, {cross['false_alarms']}/{cross['benign']}")
    typer.echo("\n" + result["reading"] + f"\n\nWrote {report}")


@app.command()
def score(text: Annotated[str, typer.Argument(help="Text to score, or - to read standard input")], model: Path | None = None):
    """Score one text and show the phrases that raised it."""
    import sys

    from plumbline.ml.registry import load_text_scorer

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        scorer = load_text_scorer(model)
    for warning in caught:
        typer.echo(f"Warning: {warning.message}", err=True)
    content = sys.stdin.read() if text == "-" else text
    value = scorer.score(content)
    typer.echo(f"{value:.3f} (review from {scorer.threshold:.3f}) {'REVIEW' if value >= scorer.threshold else 'not flagged'} [{scorer.version}{', fallback rules' if scorer.is_fallback else ''}]")
    for phrase, share in scorer.explain(content):
        typer.echo(f"  {share:+.2f}  {phrase}")
    if value < scorer.threshold:
        typer.echo("Not flagged does not mean safe.")


if __name__ == "__main__":
    app()
