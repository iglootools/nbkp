"""The `iglootools-nbkp docs` commands."""

import typer
from iglootools.api import (
    CHECK_OPTION,
    load_settings,
    regenerate_sections,
    say,
    warn,
)

from iglootools_nbkp.docs import configreference, demoexample, testmatrix
from iglootools_nbkp.paths import ROOT

app = typer.Typer(help="Generate documentation.", no_args_is_help=True)


@app.command("config-reference")
def generate_config_reference(
    *,
    check: CHECK_OPTION = False,
) -> None:
    """Regenerate the tables and notes of docs/config-reference.md."""
    regenerate_sections(
        ROOT / "docs/config-reference.md",
        configreference.render_sections(),
        name="config reference",
        command="iglootools-nbkp docs config-reference",
        check=check,
    )


@app.command("test-matrix")
def generate_test_matrix(
    *,
    check: CHECK_OPTION = False,
) -> None:
    """Regenerate the matrix of tests and test runtimes in docs/test-runtimes.md."""
    try:
        matrix = testmatrix.format_matrix(
            testmatrix.collect_tests(ROOT),
            load_settings(ROOT).suites or (),
        )
    except testmatrix.CollectionError as error:
        warn(f"Could not collect the tests: {error}")
        raise typer.Exit(1) from None
    regenerate_sections(
        ROOT / "docs/test-runtimes.md",
        {"TEST MATRIX": matrix},
        name="test matrix",
        command="iglootools-nbkp docs test-matrix",
        check=check,
    )


@app.command("demo-example")
def generate_demo_example(
    *,
    check: CHECK_OPTION = False,
) -> None:
    """Regenerate docs/config-examples/demo/ from the config of `nbkp demo seed`."""
    directory = ROOT / "docs/config-examples/demo"
    files = demoexample.render_demo_example()
    if demoexample.is_current(directory, files):
        say("The example of the demo is up to date.")
    elif check:
        warn(
            "The example of the demo is out of date."
            " Run `iglootools-nbkp docs demo-example` to regenerate it.",
        )
        raise typer.Exit(1)
    else:
        directory.mkdir(exist_ok=True)
        for name, content in files.items():
            (directory / name).write_text(content, encoding="utf-8")
        say("Updated the example of the demo.")
