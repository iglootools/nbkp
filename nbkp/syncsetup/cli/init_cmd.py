"""The ``nbkp syncs init`` command."""

from collections.abc import Callable, Sequence
from functools import partial
from typing import Annotated

import typer
from rich.console import Console

from nbkp.cliwiring.completion import complete_names
from nbkp.cliwiring.config import (
    load_config_or_exit,
    require_known_syncs,
    require_known_volumes,
    resolve_endpoints,
)
from nbkp.cliwiring.mount import managed_mount_or_exit
from nbkp.cliwiring.options import (
    CONFIG_OPTION,
    EXCLUDE_LOCATION_OPTION,
    LOCATION_OPTION,
    MOUNT_OPTION,
    NETWORK_OPTION,
    OUTPUT_OPTION,
    VOLUME_OPTION,
)
from nbkp.cliwiring.output_format import OutputFormat, echo_json
from nbkp.cliwiring.preflight import asked_off_screen
from nbkp.cliwiring.progress import StepProgressBar
from nbkp.cliwiring.runtime import runtime_of
from nbkp.config import Config, RcloneSyncConfig, SyncsFile, SyncSlug
from nbkp.credentials import CredentialFn
from nbkp.disks import format_volume_name
from nbkp.syncsetup.folders import (
    Adoption,
    FolderInit,
    FolderInitKind,
    folders_failed,
    init_folders,
    syncs_to_mark,
)
from nbkp.syncsetup.init import VolumeInit, init_failed, init_volumes, volumes_to_init
from nbkp.syncsetup.output import (
    folder_init_json,
    folder_init_message,
    folder_init_severity,
    format_volume_init,
    volume_init_json,
)
from nbkp.syncsetup.script import StepOutcome


def init_cmd(
    ctx: typer.Context,
    config: CONFIG_OPTION = None,
    output: OUTPUT_OPTION = OutputFormat.HUMAN,
    volume: VOLUME_OPTION = None,
    location: LOCATION_OPTION = None,
    *,
    exclude_location: EXCLUDE_LOCATION_OPTION = None,
    network: NETWORK_OPTION = None,
    mount: MOUNT_OPTION = True,
    apply: Annotated[
        bool,
        typer.Option("--apply", help="Create what is missing, not only show it"),
    ] = False,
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
    adopt: Annotated[
        list[str] | None,
        typer.Option(
            "--adopt",
            metavar="SYNC",
            help=(
                "Mark the cloud folder of this sync as its own, whatever is there. It"
                " shares it with the syncs that have it already where that is safe, and"
                " takes it from the others, which then stop. Repeat it for others"
            ),
            autocompletion=complete_names(
                lambda config, _: [
                    sync.slug for sync in syncs_to_mark(config, config.volumes)
                ],
                syncs=SyncsFile.OPTIONAL,
            ),
        ),
    ] = None,
    adopt_all: Annotated[
        bool,
        typer.Option(
            "--adopt-all",
            help=(
                "Also mark the cloud folders that have files and no marker, or that"
                " their sync can share with those that have them. Others that belong to"
                " another sync are left alone"
            ),
        ),
    ] = False,
) -> None:
    """
    Prepare each volume for its syncs: marker files, folders and the snapshot layout.

    By itself, it mounts the drives and shows what is missing. With --apply, it creates
    it. It never changes nor deletes what is there, never creates a folder to back up,
    and writes nothing where a drive should be mounted and is not. It is safe to run
    again, also after it was stopped.

    It also marks the folders that rclone syncs write to on cloud services, as no sync
    writes to one that is not marked for it. A folder that has files already needs
    --adopt-all, or --adopt with the name of the sync: look first at whether it is the
    right one, since a sync deletes what its source does not have. Two syncs can share a
    folder when no file passes the filters of both.

    Exits with code 1 when something is left that it cannot do. A drive or a service
    that is not there is skipped.
    """
    runtime = runtime_of(ctx)
    cfg = load_config_or_exit(runtime, config, output)
    names = require_known_volumes(cfg, volume, output)
    on_system_disk = require_known_volumes(cfg, allow_system_disk, output)
    adopted = require_known_syncs(cfg, adopt, output)
    resolved = resolve_endpoints(
        cfg,
        location,
        exclude_location,
        network,
        output,
        ssh_config_path=runtime.ssh_config_path(),
    )
    slugs = volumes_to_init(cfg, names)
    syncs = syncs_to_mark(cfg, slugs)
    adoption = Adoption(adopt_all, _checked_adoption(adopted or [], syncs))
    with managed_mount_or_exit(
        # The drives of the others stay as they are.
        cfg.model_copy(update={"volumes": {s: cfg.volumes[s] for s in slugs}}),
        resolved,
        runtime=runtime,
        writes=apply,
        mount=mount,
        output_format=output,
    ) as session:
        mounted = {**cfg.volumes, **session.config.volumes}
        mounted_cfg = cfg.model_copy(update={"volumes": mounted})
        results = init_volumes(
            mounted_cfg,
            resolved,
            slugs,
            apply=apply,
            system_disk=on_system_disk or (),
            run=runtime.run,
        )
        mark = partial(
            init_folders,
            mounted_cfg,
            resolved,
            syncs,
            apply=apply,
            adoption=adoption,
            run=runtime.run,
        )
        match output:
            case OutputFormat.JSON:
                folders = mark(credential_fn=session.credential_fn)
                echo_json(
                    {
                        "volumes": [volume_init_json(result) for result in results],
                        "folders": [folder_init_json(folder) for folder in folders],
                    },
                )
            case OutputFormat.HUMAN:
                console = Console()
                _print_volumes(console, cfg, results)
                folders = _mark_with_progress(mark, cfg, session.credential_fn, syncs)
                _print_next(console, results, folders)
        if init_failed(results) or folders_failed(folders):
            raise typer.Exit(1)


def _checked_adoption(
    names: Sequence[SyncSlug],
    syncs: Sequence[RcloneSyncConfig],
) -> frozenset[SyncSlug]:
    """Return *names*, or exit 2 when one of them has no folder that this marks."""
    others = [name for name in names if name not in {sync.slug for sync in syncs}]
    if others:
        message = (
            f"{', '.join(others)}: only an enabled rclone sync that writes to a"
            " service, from one of the volumes looked at, has a folder to adopt"
        )
        raise typer.BadParameter(message, param_hint="--adopt")
    return frozenset(names)


def _print_volumes(console: Console, cfg: Config, results: list[VolumeInit]) -> None:
    for result in results:
        name = format_volume_name(cfg.volumes[result.volume_slug])
        console.print(format_volume_init(result, name), soft_wrap=True)
    if not results:
        console.print("No sync uses these volumes.")


def _mark_with_progress(
    mark: Callable[..., list[FolderInit]],
    cfg: Config,
    credential_fn: CredentialFn,
    syncs: Sequence[RcloneSyncConfig],
) -> list[FolderInit]:
    """Mark the folders of *syncs*, with a line for each as soon as it is done."""
    if not syncs:
        return []
    Console().print("Cloud folders", style="bold")
    with StepProgressBar(len(syncs)) as bar:
        return mark(
            credential_fn=asked_off_screen(credential_fn, cfg.credential_provider, bar),
            on_start=lambda slug: bar.on_start(f"Looking at the folder of {slug}..."),
            on_end=lambda result: bar.on_end(
                folder_init_message(result),
                folder_init_severity(result),
            ),
        )


def _print_next(
    console: Console,
    results: list[VolumeInit],
    folders: list[FolderInit],
) -> None:
    if any(
        folder.kind in {FolderInitKind.HAS_FILES, FolderInitKind.CAN_BE_SHARED}
        for folder in folders
    ):
        console.print(
            "\nSome folders have files and no marker, or those of other syncs. Check"
            " that each is the right one for its sync, which will delete what its"
            " source does not have. Then add --adopt-all, or --adopt SYNC for only some"
            " of them.",
            soft_wrap=True,
        )
    if _has_missing(results) or any(
        folder.kind is FolderInitKind.NOT_MARKED for folder in folders
    ):
        console.print("\nNothing was created. To do it, add --apply.")


def _has_missing(results: list[VolumeInit]) -> bool:
    return any(
        step.outcome is StepOutcome.MISSING
        for result in results
        for step in result.steps
    )
