"""The options that the commands of ``nbkp hosts`` share: what the setup is made of."""

from typing import Annotated

import typer

from nbkp.cliwiring.completion import complete_names
from nbkp.cliwiring.runtime import Runtime
from nbkp.config import Config
from nbkp.hosts import CONSOLE_HELPERS, DRIVE_TOOLS, Distro, linux_hosts


def _host_names(config: Config, runtime: Runtime) -> list[str]:
    """Return every name of the hosts that have volumes."""
    hosts = linux_hosts(
        config,
        # As the config has them: how ssh connects to a host changes no name.
        config.ssh_endpoints,
        runtime.local_user(),
        local_is_linux=runtime.platform == "linux",
    )
    return [name for host in hosts for name in host.names]


HOST_OPTION = Annotated[
    str | None,
    typer.Option(
        "--host",
        "-H",
        help=(
            "Host to set up: the slug of one of its SSH endpoints, or `localhost`."
            " Default: all of them. Required where only one fits, as in a file, when"
            " the config has several"
        ),
        autocompletion=complete_names(_host_names),
    ),
]

USER_OPTION = Annotated[
    list[str] | None,
    typer.Option(
        "--user",
        "-u",
        metavar="HOST=USER",
        help=(
            "System user the polkit rule of a host authorizes, such as `nas=nbkp`."
            " Repeat it for other hosts. Default: the user nbkp is on the host, which"
            " is that of the SSH endpoint, or the current user"
        ),
    ),
]

DISTRO_OPTION = Annotated[
    Distro | None,
    typer.Option(
        "--distro",
        help=(
            "Linux distribution of the host, or the one it derives from. Default: show"
            " the commands of each, and let the script find out on the host"
        ),
    ),
]

INSTALL_APPS_OPTION = Annotated[
    bool,
    typer.Option(
        "--install-apps/--no-install-apps",
        help=(
            "Install the packages: udisks, and the tools that the syncs of the host"
            " run, such as rsync"
        ),
    ),
]

WRITE_CONF_OPTION = Annotated[
    bool,
    typer.Option(
        "--write-conf/--no-write-conf",
        help=(
            "Write the configuration: the polkit rule, and what udisks needs for some"
            " volumes"
        ),
    ),
]

WITH_DRIVE_TOOLS_OPTION = Annotated[
    bool,
    typer.Option(
        "--with-drive-tools",
        help=(
            "Also install what partitioning, encrypting and formatting a new drive"
            f" takes: {', '.join(DRIVE_TOOLS)}"
        ),
    ),
]

WITH_CONSOLE_HELPERS_OPTION = Annotated[
    bool,
    typer.Option(
        "--with-console-helpers",
        help=(
            "Also install what makes working on the host easier, which nbkp does not"
            f" use: {', '.join(CONSOLE_HELPERS)}"
        ),
    ),
]
