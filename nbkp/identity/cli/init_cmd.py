"""The ``nbkp init`` command."""

from collections.abc import Callable
from functools import partial
from typing import Annotated

import typer
from rich.console import Console

from nbkp.cliwiring.config import (
    load_config_files_or_exit,
    require_known_syncs,
    require_known_volumes,
    resolve_endpoints,
)
from nbkp.cliwiring.errors import exit_on_error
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
from nbkp.cliwiring.runtime import runtime_of
from nbkp.config import Config, SyncsFile, SyncSlug
from nbkp.credentials import CredentialFn
from nbkp.disks import format_volume_name
from nbkp.identity.init_handler import (
    InitObserver,
    InitRequest,
    InitResult,
    init_places,
)
from nbkp.identity.init_volumes import VolumeInit
from nbkp.identity.output.init import (
    folder_init_message,
    folder_init_severity,
    format_volume_init,
    init_end,
    init_json,
)
from nbkp.identity.scope import scope_of
from nbkp.lockfile import LOCK_FILE, LockFileError
from nbkp.theme import dry_run_labeled


def init_cmd(
    ctx: typer.Context,
    config: CONFIG_OPTION = None,
    output: OUTPUT_OPTION = OutputFormat.HUMAN,
    volume: VOLUME_OPTION = None,
    sync: SYNC_OPTION = None,
    *,
    location: LOCATION_OPTION = None,
    init_all: Annotated[
        bool,
        typer.Option(
            "--all",
            help=(
                "See to all that has no id yet, except what nbkp cannot be sure of:"
                " name it"
            ),
        ),
    ] = False,
    allow_existing_files: Annotated[
        bool,
        typer.Option(
            "--allow-existing-files",
            help=(
                "Also give an id to the destinations that have files already, which"
                " the next run may delete"
            ),
        ),
    ] = False,
    dry_run: DRY_RUN_OPTION = False,
    exclude_location: EXCLUDE_LOCATION_OPTION = None,
    network: NETWORK_OPTION = None,
    mount: MOUNT_OPTION = True,
    allow_system_disk: Annotated[
        list[str] | None,
        typer.Option(
            "--allow-system-disk",
            metavar="VOLUME",
            help=(
                "This volume is meant to be on the disk of the system, and not on a"
                " drive that is not mounted. Repeat it for others"
            ),
        ),
    ] = None,
) -> None:
    """
    Give drives and folders an id, and prepare them for their syncs.

    By itself, it mounts the drives and only shows what has no id yet. Check it, then
    see to a drive with --volume, to a sync with its source and destination with
    --sync, or to all of it with --all. A drive can get its id before any sync uses it.

    The id is in a small file, and nbkp relies on it from then on. So it first makes
    sure that each drive is the one of the config, and writes nothing to a volume on
    which something is not as expected. What it cannot be sure of has to be named: a
    volume that the config only has a path for, a place that had an id and has none any
    more, and a destination that has files already.

    Folders and the snapshot layout are created where they are missing. It never
    replaces an id, never changes nor deletes your files, and never creates a folder to
    back up. It is safe to run again, also after it was stopped: a drive or a service
    that is not there is skipped, until the next time.

    The folders of rclone syncs on cloud services get an id too. Two syncs can write to
    the same one when no file passes the filters of both.

    The next run records the ids in nbkp.lock. Exits with code 1 when something is left
    that it cannot do, or that has to be named.
    """
    names_some = bool(volume) or bool(sync)
    if init_all and names_some:
        message = "it is for everything: give either it, or --volume and --sync"
        raise typer.BadParameter(message, param_hint="--all")
    runtime = runtime_of(ctx)
    loaded = load_config_files_or_exit(
        runtime,
        config,
        output,
        syncs=SyncsFile.OPTIONAL,
    )
    cfg = loaded.config
    scope = scope_of(
        cfg,
        require_known_volumes(cfg, volume, output) or (),
        require_known_syncs(cfg, sync, output) or (),
    )
    on_system_disk = require_known_volumes(cfg, allow_system_disk, output)
    resolved = resolve_endpoints(
        cfg,
        location,
        exclude_location,
        network,
        output,
        ssh_config_path=runtime.ssh_config_path(),
    )
    request = InitRequest(
        loaded.directory / LOCK_FILE,
        scope,
        everything=init_all,
        only_shows=not (init_all or names_some),
        existing_files=allow_existing_files,
        dry_run=dry_run,
        system_disk=tuple(on_system_disk or ()),
        platform=runtime.platform,
    )
    with managed_mount_or_exit(
        # The drives of the others stay as they are.
        cfg.model_copy(update={"volumes": {s: cfg.volumes[s] for s in scope.volumes}}),
        resolved,
        runtime=runtime,
        writes=request.writes,
        mount=mount,
        output_format=output,
    ) as session:
        mounted = {**cfg.volumes, **session.config.volumes}
        cfg = cfg.model_copy(update={"volumes": mounted})
        init_all_of = partial(init_places, request, cfg, resolved, run=runtime.run)
        try:
            match output:
                case OutputFormat.JSON:
                    result = init_all_of(credential_fn=session.credential_fn)
                    echo_json(init_json(result, request))
                case OutputFormat.HUMAN:
                    result = _init_with_progress(
                        init_all_of,
                        cfg,
                        request,
                        session.credential_fn,
                    )
                    Console().print(f"\n{init_end(result, request)}", soft_wrap=True)
        except LockFileError as e:
            exit_on_error(e, output)
        if not result.is_done(can_wait=request.only_shows):
            raise typer.Exit(1)


def _init_with_progress(
    init_all_of: Callable[..., InitResult],
    cfg: Config,
    request: InitRequest,
    credential_fn: CredentialFn,
) -> InitResult:
    """Prepare them, with the lines for each volume and folder as soon as it is done."""
    console = Console()
    if request.dry_run:
        console.print(dry_run_labeled("What would be created:"))

    def show_volume(result: VolumeInit) -> None:
        name = format_volume_name(cfg.volumes[result.volume_slug])
        console.print(format_volume_init(result, name), soft_wrap=True)

    cloud_syncs = request.scope.cloud_syncs
    with StepProgressBar(len(cloud_syncs)) as bar:

        def start_folder(slug: SyncSlug) -> None:
            if slug == cloud_syncs[0].slug:
                console.print("Cloud folders", style="bold")
            bar.on_start(f"Looking at the folder of {slug}...")

        return init_all_of(
            credential_fn=asked_off_screen(credential_fn, cfg.credential_provider, bar),
            observer=InitObserver(
                on_volume=show_volume,
                on_folder_start=start_folder,
                on_folder=lambda result: bar.on_end(
                    folder_init_message(result),
                    folder_init_severity(result),
                ),
            ),
        )
