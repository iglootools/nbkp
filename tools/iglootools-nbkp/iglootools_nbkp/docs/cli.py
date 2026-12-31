"""The `iglootools-nbkp docs` commands."""

import typer
from iglootools.api import CHECK_OPTION, load_settings, regenerate_sections, warn

from iglootools_nbkp.docs import configreference, testmatrix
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
