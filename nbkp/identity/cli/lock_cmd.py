"""The ``nbkp lock`` command."""

from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console

from nbkp.cliwiring.completion import complete_names
from nbkp.cliwiring.config import (
    load_config_files_or_exit,
    require_known_services,
    require_known_syncs,
    require_known_volumes,
    resolve_endpoints,
)
from nbkp.cliwiring.errors import exit_on_error
from nbkp.cliwiring.identity import exit_on_leftovers
from nbkp.cliwiring.lock import run_lock_or_exit
from nbkp.cliwiring.mount import managed_mount_or_exit
from nbkp.cliwiring.options import (
    CONFIG_OPTION,
    DRY_RUN_OPTION,
    EXCLUDE_LOCATION_OPTION,
    LOCATION_OPTION,
    MOUNT_OPTION,
    NETWORK_OPTION,
    OUTPUT_OPTION,
    SYNC_OPTION,
    VOLUME_OPTION,
)
from nbkp.cliwiring.output_format import OutputFormat, echo_json
from nbkp.cliwiring.preflight import asked_off_screen
from nbkp.cliwiring.progress import StepProgressBar
from nbkp.cliwiring.runtime import Runtime, runtime_of
from nbkp.config import Config, SyncsFile
from nbkp.credentials import CredentialFn
from nbkp.disks import format_volume_name
from nbkp.identity.lock_handler import (
    LockRequest,
    LockResult,
    prune_lock,
    update_lock,
)
from nbkp.identity.output.lock import (
    format_lock_result,
    format_pruned,
    leftovers_json,
    lock_json,
)
from nbkp.identity.scope import scope_of
from nbkp.lockfile import LOCK_FILE, LockFileError


def lock_cmd(
    ctx: typer.Context,
    config: CONFIG_OPTION = None,
    output: OUTPUT_OPTION = OutputFormat.HUMAN,
    volume: VOLUME_OPTION = None,
    sync: SYNC_OPTION = None,
    *,
    service: Annotated[
        list[str] | None,
        typer.Option(
            "--service",
            help=(
                "Service(s) to accept the new address of, such as a database that"
                " moved, or the new repository of"
            ),
            autocompletion=complete_names(
                lambda config, _: config.services,
                syncs=SyncsFile.OPTIONAL,
            ),
        ),
    ] = None,
    prune: Annotated[
        bool,
        typer.Option(
            "--prune",
            help=(
                "Remove what the config no longer has, and do nothing else. It needs no"
                " drive"
            ),
        ),
    ] = False,
    reset: Annotated[
        bool,
        typer.Option(
            "--reset",
            help=(
                "Start from an empty lock. It also forgets the drives that are away, so"
                " keep it for exceptional cases"
            ),
        ),
    ] = False,
    dry_run: DRY_RUN_OPTION = False,
    location: LOCATION_OPTION = None,
    exclude_location: EXCLUDE_LOCATION_OPTION = None,
    network: NETWORK_OPTION = None,
    mount: MOUNT_OPTION = True,
) -> None:
    """
    Record the ids of the drives and folders, and what each destination is a copy of.

    They are kept in nbkp.lock, beside the config: keep it with the config. Only that
    file is written, never a drive.

    Each run adds what is new for its syncs. This command does it without a backup, for
    the whole config, and is what accepts a change.

    It mounts the drives, and adds what is new. What conflicts with the lock is left as
    it is, and shown: another drive or folder than before, a service at another
    address, a destination that gets another source, or a copy that goes back to its
    source. Correct the config or the drive. If it is meant, accept it by its name,
    with --volume, --sync or --service. A drive that is not there keeps what the lock
    has of it, until the next time.

    When something was renamed in the config, or removed from it, run it with --prune
    first.

    Exits with code 1 when something conflicts, or has no id yet: nbkp init gives it
    one.
    """
    names_some = any((volume, sync, service))
    if sum((prune, reset, names_some)) > 1:
        message = "give only one of them, or --volume, --sync and --service"
        raise typer.BadParameter(message, param_hint="--prune, --reset")
    runtime = runtime_of(ctx)
    loaded = load_config_files_or_exit(
        runtime,
        config,
        output,
        syncs=SyncsFile.OPTIONAL,
    )
    cfg = loaded.config
    lock_file = loaded.directory / LOCK_FILE
    if prune:
        _prune(lock_file, cfg, runtime, output, dry_run=dry_run)
        return
    scope = scope_of(
        cfg,
        require_known_volumes(cfg, volume, output) or (),
        require_known_syncs(cfg, sync, output) or (),
        require_known_services(cfg, service, output) or (),
    )
    request = LockRequest(
        lock_file,
        scope,
        is_reset=reset,
        dry_run=dry_run,
        platform=runtime.platform,
    )
    if not reset:
        exit_on_leftovers(lock_file, cfg, output)
    resolved = resolve_endpoints(
        cfg,
        location,
        exclude_location,
        network,
        output,
        ssh_config_path=runtime.ssh_config_path(),
    )
    with managed_mount_or_exit(
        # The drives of the others stay as they are.
        cfg.model_copy(update={"volumes": {s: cfg.volumes[s] for s in scope.volumes}}),
        resolved,
        runtime=runtime,
        writes=not dry_run,
        mount=mount,
        output_format=output,
    ) as session:
        mounted = {**cfg.volumes, **session.config.volumes}
        cfg = cfg.model_copy(update={"volumes": mounted})
        try:
            result = _update_with_progress(
                partial(update_lock, request, cfg, resolved, run=runtime.run),
                cfg,
                request,
                session.credential_fn,
            )
        except LockFileError as e:
            exit_on_error(e, output)
        _show(result, request, cfg, output)
        if not result.is_done:
            raise typer.Exit(1)


def _update_with_progress(
    update: Callable[..., LockResult],
    cfg: Config,
    request: LockRequest,
    credential_fn: CredentialFn,
) -> LockResult:
    """Look at the services with a bar, as each takes a few seconds."""
    with StepProgressBar(len(request.scope.service_syncs)) as bar:
        return update(
            credential_fn=asked_off_screen(credential_fn, cfg.credential_provider, bar),
            on_service=lambda slug: bar.on_start(f"Asking the service of {slug}..."),
        )


def _show(
    result: LockResult,
    request: LockRequest,
    cfg: Config,
    output: OutputFormat,
) -> None:
    match output:
        case OutputFormat.JSON:
            echo_json(lock_json(result, request))
        case OutputFormat.HUMAN:
            names = {s: format_volume_name(v) for s, v in cfg.volumes.items()}
            shown = format_lock_result(result, request, names)
            Console().print(shown, soft_wrap=True)


def _prune(
    lock_file: Path,
    cfg: Config,
    runtime: Runtime,
    output: OutputFormat,
    *,
    dry_run: bool,
) -> None:
    path = runtime.run_lock_path()
    with run_lock_or_exit(runtime.run_lock, path, output, needed=not dry_run):
        try:
            left = prune_lock(lock_file, cfg, dry_run=dry_run)
        except LockFileError as e:
            exit_on_error(e, output)
    match output:
        case OutputFormat.JSON:
            echo_json(leftovers_json(left, dry_run=dry_run))
        case OutputFormat.HUMAN:
            Console().print(format_pruned(left, dry_run=dry_run), soft_wrap=True)
