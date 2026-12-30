"""
Mount and unmount the mount-managed volumes of a config, one after the other.

Each volume's steps are its mount engine's; :mod:`.session` runs these passes around
a command.
"""

from collections.abc import Callable, Collection
from functools import partial
from types import MappingProxyType

from nbkp.config import (
    Config,
    MountConfig,
    SshEndpointSlug,
    Volume,
    VolumeSlug,
    endpoint_of,
    possible_holders,
)
from nbkp.credentials import CredentialFn
from nbkp.disks.mount_order import next_to_mount
from nbkp.disks.selection import lifecycle_volumes
from nbkp.disks.status import check_mount_status
from nbkp.mountengine.engines import engine_of
from nbkp.mountengine.observation import MountObservation, apply_effective_paths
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
from nbkp.remote.dispatch import VolumeCommandRunner, run_on_volume
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.remote.errors import ssh_connection_errors


def mount_volumes(
    config: Config,
    resolved_endpoints: ResolvedEndpoints,
    passphrase_fn: CredentialFn,
    *,
    names: list[VolumeSlug] | None = None,
    on_found: Callable[[VolumeSlug, FoundState], None] | None = None,
    on_mount_start: Callable[[VolumeSlug], None] | None = None,
    on_mount_end: Callable[[VolumeSlug, MountResult], None] | None = None,
    run: VolumeCommandRunner = run_on_volume,
) -> list[MountResult]:
    """
    Mount all volumes with mount config. Idempotent: skips already mounted.

    A disk image is mounted after the volume it is on. When only mounting tells which
    one that is, the image waits until its file is there, or nothing else is left.

    *on_found* gets each volume's state as its engine reports it.
    """

    def _mount_one(
        slug: VolumeSlug,
        vol: Volume,
        mount_cfg: MountConfig,
    ) -> MountResult:
        if on_mount_start is not None:
            on_mount_start(slug)
        result = engine_of(mount_cfg).mount(
            vol,
            resolved_endpoints,
            passphrase_fn,
            on_found=(
                partial(on_found, slug) if on_found is not None else lambda _: None
            ),
            run=run,
        )
        if on_mount_end is not None:
            on_mount_end(slug, result)
        return result

    pending = lifecycle_volumes(config, resolved_endpoints, names)
    results: list[MountResult] = []
    # A loop: what is mounted tells what can be mounted next.
    while pending:
        silent = {
            endpoint_of(config.volumes[result.volume_slug])
            for result in results
            if not result.host_answered
        }
        chosen = next_to_mount(
            pending,
            config.volumes,
            lambda vol, image, silent=silent: (
                endpoint_of(vol) in silent
                or _is_there(vol, image, resolved_endpoints, run)
            ),
        )
        results.append(_mount_one(*chosen))
        pending = [volume for volume in pending if volume[0] != chosen[0]]
    return results


def _is_there(
    vol: Volume,
    image: str,
    resolved_endpoints: ResolvedEndpoints,
    run: VolumeCommandRunner,
) -> bool:
    try:
        found = run(["test", "-e", image], vol, resolved_endpoints, idempotent=True)
    except ssh_connection_errors():
        # Mounting it tells why.
        return True
    return found.returncode == 0


def find_mounted(
    config: Config,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner = run_on_volume,
) -> Config:
    """
    Return *config* with where the volumes that could hold a disk image are mounted now.

    Only those without a ``path`` are looked for. One on a host that does not answer is
    left as it is, and that host is not asked again.
    """
    wanted = set[VolumeSlug]().union(*possible_holders(config.volumes).values())
    found: dict[VolumeSlug, MountObservation] = {}
    silent: set[SshEndpointSlug | None] = set()
    for slug, vol, mount in lifecycle_volumes(config, resolved_endpoints):
        if slug in wanted and endpoint_of(vol) not in silent:
            try:
                state = check_mount_status(vol, mount, resolved_endpoints, run=run)
            except ssh_connection_errors():
                silent.add(endpoint_of(vol))
            else:
                found[slug] = MountObservation(effective_path=state.effective_path)
    return apply_effective_paths(config, found)


def umount_volumes(
    config: Config,
    resolved_endpoints: ResolvedEndpoints,
    *,
    names: list[VolumeSlug] | None = None,
    mounted: Config | None = None,
    goals: UmountGoals = MappingProxyType({}),
    unreached: Collection[VolumeSlug] = (),
    on_umount_start: Callable[[VolumeSlug], None] | None = None,
    on_umount_end: Callable[[VolumeSlug, UmountResult], None] | None = None,
    run: VolumeCommandRunner = run_on_volume,
) -> list[UmountResult]:
    """
    Umount and lock all volumes with mount config.

    *goals* says what to undo on each volume (see
    :func:`mountengine.restore.plan_umount`). One it does not name is unmounted and
    locked, whoever mounted it.

    The disk images on a volume are unmounted before it. *mounted* tells which ones
    are, for a volume without a ``path``: see :func:`find_mounted`.

    *unreached* are the volumes whose host never answered while mounting. Asking it
    again would only wait for the same timeout, so they are reported as
    ``NOT_ATTEMPTED``.
    """

    def _umount_one(
        slug: VolumeSlug,
        vol: Volume,
        mount_cfg: MountConfig,
    ) -> UmountResult:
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
            else engine_of(mount_cfg).umount(
                vol,
                resolved_endpoints,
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
            mounted=mounted,
        )
    ]
