"""The options that say which host and drive ``nbkp chaos`` makes."""

from typing import Annotated

import typer

from nbkp.chaos.layouts import HostKind, Layout

ON_OPTION = Annotated[
    HostKind,
    typer.Option(
        "--on",
        help=(
            "What the drive is plugged in to: a Docker container, or a VM of Lima,"
            " which starts slower and takes every layout"
        ),
    ),
]
LAYOUT_OPTION = Annotated[
    Layout,
    typer.Option(
        "--layout",
        help="How the drive is encrypted and divided. Docker takes `plain` and `luks`",
    ),
]
