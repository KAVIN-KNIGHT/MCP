"""Optional parts, loaded when they are used. A missing package then costs one clear message, not the whole command line."""
import importlib

import typer

from plumbline.cli.render import clean, say

PARTS = {
    "eval": ("plumbline.evalkit.cli", "Run the experiments and print their results."),
    "corpus": ("plumbline.corpus.cli", "Look at the version pairs and labelled servers used for evaluation."),
    "models": ("plumbline.ml.cli", "Train, compare and check the text models."),
}
_MINILM = {"onnxruntime", "tokenizers", "huggingface_hub"}


def add_to(app: typer.Typer) -> None:
    for part, (module, text) in PARTS.items():
        # Every argument, --help included, belongs to the part.
        settings = {"allow_extra_args": True, "ignore_unknown_options": True, "allow_interspersed_args": False}
        app.command(part, help=text, add_help_option=False, context_settings=settings, rich_help_panel="Research")(_loader(part, module))


def _loader(part: str, module: str):
    def load(ctx: typer.Context) -> None:
        try:
            importlib.import_module(module).app(args=list(ctx.args), prog_name=f"plumbline {part}")
        except ImportError as error:
            say(_advice(part, module, error), err=True)
            raise typer.Exit(2) from None
    return load


def _advice(part: str, module: str, error: ImportError) -> str:
    missing = (error.name or "").partition(".")[0]
    if not missing or error.name == module or missing == "plumbline":
        return f"Error: plumbline {part} is not available in this installation ({clean(error)})."
    extra = "minilm" if missing in _MINILM else "ml"
    return f'Error: plumbline {part} needs the package {clean(missing)}. In a virtual environment: python -m pip install "plumbline[{extra}]", or -e ".[{extra}]" in a checkout.'
