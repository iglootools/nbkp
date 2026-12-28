"""The hosts that a command of ``nbkp hosts`` sets up, and what it does on each."""

from collections.abc import Collection
from dataclasses import dataclass
from pathlib import Path

import typer

from nbkp.cliwiring.config import (
    dialed_endpoints_or_exit,
    load_config_or_exit,
    require_known,
)
from nbkp.cliwiring.output_format import OutputFormat, echo_json
from nbkp.cliwiring.runtime import Runtime
from nbkp.config import Config, SshEndpointSlug, SyncsFile
from nbkp.hosts import (
    CONSOLE_HELPERS,
    DRIVE_TOOLS,
    BackupTools,
    Distro,
    LinuxHost,
    SetupPart,
    SetupStep,
    generate_setup_script,
    linux_hosts,
    setup_steps,
    volumes_on,
)
from nbkp.preflight import backup_tools_on


@dataclass(frozen=True)
class Wanted:
    """What the options that the commands share ask for."""

    host: str | None
    users: list[str] | None
    distro: Distro | None
    install_apps: bool
    write_conf: bool
    with_drive_tools: bool
    with_console_helpers: bool


@dataclass(frozen=True)
class Setup:
    """The setup of a host, with what the options ask for."""

    host: LinuxHost
    distro: Distro | None
    parts: Collection[SetupPart]
    tools: BackupTools

    @property
    def is_empty(self) -> bool:
        """Whether the host needs nothing of what the options ask for."""
        return not self.steps()

    def steps(self) -> list[SetupStep]:
        """Return what to do on the host, for a person to follow."""
        return setup_steps(self.host, self.distro, parts=self.parts, tools=self.tools)

    def script(self) -> str:
        """Return the shell script that does the steps."""
        return generate_setup_script(
            self.host,
            self.distro,
            parts=self.parts,
            tools=self.tools,
        )


@dataclass(frozen=True)
class Setups:
    """The setups of the hosts that the options choose, and the config they are from."""

    config: Config
    chosen: list[Setup]

    @property
    def ready(self) -> list[Setup]:
        """Those with something to do."""
        return [setup for setup in self.chosen if not setup.is_empty]


def choose_setups(
    runtime: Runtime,
    config_dir: Path | None,
    output: OutputFormat,
    wanted: Wanted,
) -> Setups:
    """Return the setup of each host that *wanted* chooses."""
    parts = _parts(install_apps=wanted.install_apps, write_conf=wanted.write_conf)
    extra = _extra_packages(
        parts,
        drive_tools=wanted.with_drive_tools,
        console_helpers=wanted.with_console_helpers,
    )
    config = load_config_or_exit(
        runtime,
        config_dir,
        output,
        syncs=SyncsFile.OPTIONAL,
    )
    endpoints = dialed_endpoints_or_exit(
        config,
        output,
        ssh_config_path=runtime.ssh_config_path(),
    )
    hosts = linux_hosts(
        config,
        endpoints,
        runtime.local_user(),
        local_is_linux=runtime.platform == "linux",
    )
    return Setups(
        config,
        [
            Setup(
                host=host,
                distro=wanted.distro,
                parts=parts,
                tools=_tools(config, host, parts, extra),
            )
            for host in _choose(hosts, wanted.host, wanted.users or [], output)
        ],
    )


def _tools(
    config: Config,
    host: LinuxHost,
    parts: Collection[SetupPart],
    extra: tuple[str, ...],
) -> BackupTools:
    if SetupPart.APPS not in parts:
        return BackupTools()
    return backup_tools_on(config, volumes_on(host, config)).with_packages(extra)


def _parts(*, install_apps: bool, write_conf: bool) -> frozenset[SetupPart]:
    """Return the parts of the setup that the options leave in."""
    parts = frozenset(
        part
        for part, wanted in (
            (SetupPart.APPS, install_apps),
            (SetupPart.CONF, write_conf),
        )
        if wanted
    )
    if not parts:
        message = "--no-install-apps and --no-write-conf leave nothing to set up"
        raise typer.BadParameter(message)
    return parts


def _extra_packages(
    parts: Collection[SetupPart],
    *,
    drive_tools: bool,
    console_helpers: bool,
) -> tuple[str, ...]:
    """Return the packages that the ``--with`` options add."""
    if (drive_tools or console_helpers) and SetupPart.APPS not in parts:
        message = (
            "--no-install-apps leaves out the packages that the --with options add"
        )
        raise typer.BadParameter(message)
    return (
        *(DRIVE_TOOLS if drive_tools else ()),
        *(CONSOLE_HELPERS if console_helpers else ()),
    )


def _choose(
    hosts: list[LinuxHost],
    host: str | None,
    users: list[str],
    output: OutputFormat,
) -> list[LinuxHost]:
    """Return the hosts to set up, with the users that the options give them."""
    given = [_parse_user(value) for value in users]
    named = [*([host] if host is not None else []), *(name for name, _ in given)]
    known = [name for h in hosts for name in h.names]
    unknown = [name for name in named if name not in known]
    require_known("host", unknown, known, output)
    return [
        _with_given_user(h, given) for h in hosts if host is None or host in h.names
    ]


def _parse_user(value: str) -> tuple[str, str]:
    """Return the host and the user of a ``--user`` value."""
    host, _, user = value.partition("=")
    if not host or not user:
        message = f"'{value}' is not HOST=USER, such as nas=nbkp"
        raise typer.BadParameter(message, param_hint="--user")
    return host, user


def _with_given_user(host: LinuxHost, given: list[tuple[str, str]]) -> LinuxHost:
    """Return *host* with the user that ``--user`` gives it, if any."""
    # A set, as the host can be given by several of its names.
    match sorted({user for name, user in given if name in host.names}):
        case []:
            return host
        case [user] if not host.uses_udisks:
            message = (
                f"{host.name} needs no polkit rule for {user}: udisks mounts nothing"
                " there"
            )
            raise typer.BadParameter(message, param_hint="--user")
        case [user]:
            return host.with_user(user)
        case several:
            message = f"{host.name} is given several users: {', '.join(several)}"
            raise typer.BadParameter(message, param_hint="--user")


def print_setups_json(
    setups: Setups,
    commands: dict[SshEndpointSlug, str] | None = None,
) -> None:
    """Print each host with its setup, and the one of *commands* that runs it."""
    echo_json(
        {
            "hosts": [
                _setup_json(setup, (commands or {}).get(setup.host.name))
                for setup in setups.chosen
            ],
        },
    )


def _setup_json(setup: Setup, command: str | None) -> dict[str, object]:
    host = setup.host
    rules = [host.polkit_block()] if host.uses_udisks else []
    return {
        "host": host.name,
        "ssh_endpoints": list(host.endpoints),
        "users": list(host.grants),
        "rules": [
            {"name": rule.name, "path": rule.path, "content": rule.content}
            for rule in rules
        ],
        "unpackaged_programs": list(setup.tools.unpackaged),
        "script": None if setup.is_empty else setup.script(),
        "command": command,
    }


def print_notes(setups: Setups) -> None:
    """Say what the setups leave out, so that nobody takes a host for ready."""
    if not setups.chosen:
        typer.echo("The config has no volume on a Linux host.", err=True)
    for setup in setups.chosen:
        if setup.tools.unpackaged:
            programs = ", ".join(setup.tools.unpackaged)
            typer.echo(
                f"Also make sure that {setup.host.name} has these, which nbkp knows no"
                f" package for: {programs}",
                err=True,
            )
        elif setup.is_empty:
            typer.echo(f"{setup.host.name} has nothing to set up.", err=True)
    if not setups.config.syncs and any(
        SetupPart.APPS in setup.parts for setup in setups.chosen
    ):
        typer.echo(
            "The config has no syncs yet, so this installs rsync and no other tool to"
            " sync with. Set the hosts up again once syncs.yaml is written, if its"
            " syncs need more.",
            err=True,
        )
