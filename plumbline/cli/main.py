"""Review 1 CLI. The scan command uses verdict exit codes 0/1/2."""
import json
from pathlib import Path

import typer

from plumbline.common.hashing import manifest_hash
from plumbline.common.features import extract_fusion_features
from plumbline.common.schemas import Launcher, PinRecord
from plumbline.dashboard.app import serve
from plumbline.proxy.stdio import run_stdio
from plumbline.static.scanner import scan_server
from plumbline.store.db import Store

app = typer.Typer(no_args_is_help=True)
DEFAULT_DB = Path(".plumbline/state.sqlite3")


@app.command()
def scan(source: Path, server_id: str = typer.Option(None), db: Path = typer.Option(DEFAULT_DB)):
    report, profile, _ = scan_server(source, server_id)
    Store(db).save_scan(report, profile)
    typer.echo(report.model_dump_json(indent=2))
    raise typer.Exit(code={"ALLOW": 0, "REVIEW": 1, "BLOCK": 2}[report.verdict])


@app.command()
def pin(source: Path, server_id: str = typer.Option(None), db: Path = typer.Option(DEFAULT_DB)):
    report, profile, manifest = scan_server(source, server_id)
    if report.verdict == "BLOCK":
        typer.echo("Refusing to pin a BLOCK verdict", err=True)
        raise typer.Exit(2)
    Store(db).save_scan(report, profile)
    launcher = Launcher(command="python", args=["-m", "fixtures.servers.runtime", str(source.resolve())])
    record = PinRecord(
        server_id=profile.server_id,
        manifest_hash=manifest_hash(manifest),
        profile_ref=report.profile_ref,
        launcher=launcher,
        source_snapshot=profile.source_hash,
    )
    Store(db).save_pin(record, manifest)
    typer.echo(record.model_dump_json(indent=2))


@app.command(context_settings={"allow_extra_args": True, "ignore_unknown_options": True})
def run(ctx: typer.Context, server_id: str = typer.Option(...), db: Path = typer.Option(DEFAULT_DB)):
    command = list(ctx.args)
    if command and command[0] == "--":
        command.pop(0)
    if not command:
        typer.echo("Supply a server command after --", err=True)
        raise typer.Exit(2)
    raise typer.Exit(run_stdio(command, server_id, db))


@app.command()
def dashboard(db: Path = typer.Option(DEFAULT_DB), host: str = "127.0.0.1", port: int = 8765):
    serve(db, host, port)


@app.command()
def events(db: Path = typer.Option(DEFAULT_DB)):
    typer.echo(json.dumps(Store(db).list_events(), indent=2))


@app.command()
def features(source: Path, server_id: str = typer.Option(None)):
    """Export versioned static/text feature records, without training a model."""
    _, profile, _ = scan_server(source, server_id)
    typer.echo(json.dumps([item.model_dump() for item in extract_fusion_features(profile)], indent=2))


@app.command('replay-review1')
def replay_review1(output: Path = Path('.plumbline/review1/dilli'), db: Path = typer.Option(DEFAULT_DB)):
    """Replay only controlled Dilli fixtures and save actual audit evidence."""
    from plumbline.evalkit.review1 import replay
    summary = replay(Path.cwd(), output, db)
    typer.echo(json.dumps(summary, indent=2))
    if not summary['passed']:
        raise typer.Exit(1)


if __name__ == "__main__":
    app()