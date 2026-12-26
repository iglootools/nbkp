"""
Mount and unmount the mount-managed volumes of a config, one after the other.

Each volume's steps are its mount engine's; :mod:`.session` runs these passes around
a command.
"""

from collections.abc import Callable, Collection
from functools import partial
from types import MappingProxyType

from nbkp.config import Config, MountConfig, Volume
from nbkp.credentials import CredentialFn
from nbkp.disks.selection import lifecycle_volumes
from nbkp.mountengine.restore import (
    UMOUNT_AND_LOCK,
    FoundState,
    UmountGoals,
)
from nbkp.mountengine.results import (
    LifecycleFailure,
    MountResult,
    UmountFailureKind,
    UmountResult,
)
from nbkp.mountengine.udisks.lifecycle import mount_volume, umount_volume
from nbkp.remote.dispatch import VolumeCommandRunner, run_on_volume
from nbkp.remote.endpoints import ResolvedEndpoints


def mount_volumes(
    config: Config,
    resolved_endpoints: ResolvedEndpoints,
    passphrase_fn: CredentialFn,
    *,
    names: list[str] | None = None,
    on_found: Callable[[str, FoundState], None] | None = None,
    on_mount_start: Callable[[str], None] | None = None,
    on_mount_end: Callable[[str, MountResult], None] | None = None,
    run: VolumeCommandRunner = run_on_volume,
) -> list[MountResult]:
    """
    Mount all volumes with mount config. Idempotent: skips already mounted.

    *on_found* gets each volume's state as :func:`mount_volume` reports it.
    """

    def _mount_one(slug: str, vol: Volume, mount_cfg: MountConfig) -> MountResult:
        if on_mount_start is not None:
            on_mount_start(slug)
        result = mount_volume(
            volume=vol,
            mount_config=mount_cfg,
            resolved_endpoints=resolved_endpoints,
            passphrase_fn=passphrase_fn,
            on_found=(
                partial(on_found, slug) if on_found is not None else lambda _: None
            ),
            run=run,
        )
        if on_mount_end is not None:
            on_mount_end(slug, result)
        return result

    return [
        _mount_one(slug, vol, mount_cfg)
        for slug, vol, mount_cfg in lifecycle_volumes(config, resolved_endpoints, names)
    ]


def umount_volumes(
    config: Config,
    resolved_endpoints: ResolvedEndpoints,
    *,
    names: list[str] | None = None,
    goals: UmountGoals = MappingProxyType({}),
    unreached: Collection[str] = (),
    on_umount_start: Callable[[str], None] | None = None,
    on_umount_end: Callable[[str, UmountResult], None] | None = None,
    run: VolumeCommandRunner = run_on_volume,
) -> list[UmountResult]:
    """
    Umount and lock LUKS for all volumes with mount config.

    *goals* says what to undo on each volume (see
    :func:`mountengine.restore.plan_umount`). One it does not name is unmounted and
    locked, whoever mounted it.  Umounts in reverse order.

    *unreached* are the volumes whose host never answered while mounting. Asking it
    again would only wait for the same timeout, so they are reported as
    ``NOT_ATTEMPTED``.
    """

    def _umount_one(slug: str, vol: Volume, mount_cfg: MountConfig) -> UmountResult:
        if on_umount_start is not None:
            on_umount_start(slug)
        result = (
            UmountResult(
                volume_slug=slug,
                success=False,
                failure_reason=UmountFailureKind.NOT_ATTEMPTED,
                failure=LifecycleFailure(),
            )
            if slug in unreached
            else umount_volume(
                volume=vol,
                mount_config=mount_cfg,
                resolved_endpoints=resolved_endpoints,
                goal=goals.get(slug, UMOUNT_AND_LOCK),
                run=run,
            )
        )
        if on_umount_end is not None:
            on_umount_end(slug, result)
        return result

    return [
        _umount_one(slug, vol, mount_cfg)
        for slug, vol, mount_cfg in lifecycle_volumes(
            config,
            resolved_endpoints,
            names,
            mounting=False,
        )
    ]
