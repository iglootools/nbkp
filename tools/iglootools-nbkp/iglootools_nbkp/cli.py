"""The `iglootools-nbkp` command: the group of each package."""

import typer

from iglootools_nbkp.computer.cli import app as computer_app
from iglootools_nbkp.docs.cli import app as docs_app
from iglootools_nbkp.testruntime.cli import app as runtime_app
from iglootools_nbkp.tutorialgraphs.cli import app as tutorial_graphs_app

app = typer.Typer(
    help="Development commands specific to nbkp.",
    no_args_is_help=True,
)
app.add_typer(docs_app, name="docs")
app.add_typer(runtime_app, name="test-runtime")
app.add_typer(computer_app, name="computer")
app.add_typer(tutorial_graphs_app, name="tutorial-graphs")
