"""The ``nbkp hosts setup-script`` command."""

import hashlib
import shlex
from collections.abc import Sequence
from typing import Annotated

import typer

from nbkp.cliwiring.config import resolve_endpoints
from nbkp.cliwiring.options import CONFIG_OPTION, OUTPUT_OPTION
from nbkp.cliwiring.output_format import OutputFormat
from nbkp.cliwiring.runtime import runtime_of
from nbkp.cliwiring.scripts import (
    CLIPBOARD_OPTION,
    COPY_OPTION,
    HostScript,
    emit_scripts,
    require_one_way,
    script_failed,
)
from nbkp.config import SshEndpointSlug
from nbkp.hosts.cli.options import (
    DISTRO_OPTION,
    HOST_OPTION,
    INSTALL_APPS_OPTION,
    USER_OPTION,
    WITH_CONSOLE_HELPERS_OPTION,
    WITH_DRIVE_TOOLS_OPTION,
    WRITE_CONF_OPTION,
)
from nbkp.hosts.cli.setups import (
    Wanted,
    choose_setups,
    print_notes,
    print_setups_json,
)
from nbkp.paste import EXPIRY_DAYS, SERVICE, UploadError, UploadFn, encrypt_text

FILE_NAME = "nbkp-setup.sh"

_PUBLIC = (
    f"The script is public for {EXPIRY_DAYS} day. Read it, then run this on {{host}}:"
)
_ENCRYPTED = "The script is encrypted, and this command has the key. Run it on {host}:"


def setup_script_cmd(
    ctx: typer.Context,
    *,
    config: CONFIG_OPTION = None,
    host: HOST_OPTION = None,
    users: USER_OPTION = None,
    distro: DISTRO_OPTION = None,
    install_apps: INSTALL_APPS_OPTION = True,
    write_conf: WRITE_CONF_OPTION = True,
    with_drive_tools: WITH_DRIVE_TOOLS_OPTION = False,
    with_console_helpers: WITH_CONSOLE_HELPERS_OPTION = False,
    copy: COPY_OPTION = False,
    clipboard: CLIPBOARD_OPTION = False,
    upload: Annotated[
        bool,
        typer.Option(
            "--upload",
            help=(
                f"Upload the script to {SERVICE}, and print a command for the host that"
                " downloads and runs it. Anyone with the address can read it, for"
                f" {EXPIRY_DAYS} day. It holds the name of the backup user"
            ),
        ),
    ] = False,
    encrypt: Annotated[
        bool,
        typer.Option(
            "--encrypt",
            help=(
                "Encrypt the script before the upload. Only the printed command has the"
                " key. The host needs `openssl`"
            ),
        ),
    ] = False,
    output: OUTPUT_OPTION = OutputFormat.HUMAN,
) -> None:
    """
    Write a script that sets up each Linux host.

    nbkp does not run it: you do, on the host, as root. It is safe to run again, also on
    a host that is partly set up: it only adds what is missing.
    """
    require_one_way(copy=copy, clipboard=clipboard, upload=upload)
    if encrypt and not upload:
        message = "--encrypt is for --upload"
        raise typer.BadParameter(message)
    runtime = runtime_of(ctx)
    setups = choose_setups(
        runtime,
        config,
        output,
        Wanted(
            host=host,
            users=users,
            distro=distro,
            install_apps=install_apps,
            write_conf=write_conf,
            with_drive_tools=with_drive_tools,
            with_console_helpers=with_console_helpers,
        ),
    )
    scripts = [
        HostScript(setup.host.name, setup.script(), setup.host.reached_by)
        for setup in setups.ready
    ]
    commands = (
        _upload_scripts(scripts, runtime.upload, output, encrypt=encrypt)
        if upload
        else emit_scripts(
            scripts,
            FILE_NAME,
            resolve_endpoints(
                setups.config,
                None,
                None,
                None,
                output,
                ssh_config_path=runtime.ssh_config_path(),
            ),
            copy=copy,
            clipboard=clipboard,
            choose_with="--host",
            runtime=runtime,
            output=output,
        )
    )
    match output:
        case OutputFormat.JSON:
            print_setups_json(setups, commands)
        case OutputFormat.HUMAN:
            print_notes(setups)


def _upload_scripts(
    scripts: Sequence[HostScript],
    upload: UploadFn,
    output: OutputFormat,
    *,
    encrypt: bool,
) -> dict[SshEndpointSlug, str]:
    """Upload each of *scripts*, and return the command that runs it, by host."""
    commands: dict[SshEndpointSlug, str] = {}
    # Each command as soon as it is there, so that a later failure loses none.
    for script in scripts:
        try:
            command = _upload(script.content, upload, encrypt=encrypt)
        except UploadError as e:
            script_failed(output, "upload", f"upload the script to {SERVICE}", e)
        commands[script.host] = command
        if output is OutputFormat.HUMAN:
            explanation = _ENCRYPTED if encrypt else _PUBLIC
            typer.echo(explanation.format(host=script.host), err=True)
            typer.echo(command)
    return commands


def _upload(script: str, upload: UploadFn, *, encrypt: bool) -> str:
    """Upload *script*, and return the command that runs it on its host."""
    content, key = encrypt_text(script) if encrypt else (script, None)
    url = shlex.quote(upload(content))
    fetch = (
        f'curl -fsSL {url} -o "$f"'
        if key is None
        else f"curl -fsSL {url} | openssl enc -d -aes-256-cbc -pbkdf2 -a"
        f' -pass pass:{key} -out "$f"'
    )
    digest = hashlib.sha256(script.encode()).hexdigest()
    # Checked, as anyone who runs the service could change what it serves.
    return (
        f"f=$(mktemp) && {fetch}"
        f' && echo "{digest}  $f" | sha256sum -c - && sudo sh "$f"'
    )
