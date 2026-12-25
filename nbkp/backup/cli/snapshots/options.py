"""Options the ``snapshots`` commands share, each declared once."""

from typing import Annotated

import typer

from nbkp.cliwiring.choices import kebab_choice
from nbkp.policy import Strictness

STRICTNESS_OPTION = Annotated[
    Strictness,
    typer.Option(
        "--strictness",
        "-S",
        **kebab_choice(Strictness),
        show_default=False,
        help=(
            "How to handle preflight errors:"
            " ignore-none (inactive syncs fail),"
            " ignore-inactive (skip expected-inactive, default)"
        ),
    ),
]
