"""
Volume and SSH endpoint observation: raw state and capabilities.

Two levels of observation:

1. **SSH endpoint** — host reachability, host-level tool availability
   (rsync, btrfs, stat, findmnt, zfs), mount management tool availability
   (udisksctl + a running udisksd, lsblk, the udisks2-btrfs module).
   Probed once per unique host.
2. **Volume** — sentinel existence, filesystem properties, mount
   config validation, and runtime mount state.  Probed once per volume
   whose SSH endpoint is active.

No error interpretation happens here — the ``status`` package translates
diagnostics into errors using ``SshEndpointToolNeeds``,
``SshEndpointStatus.from_diagnostics`` and ``VolumeStatus.from_diagnostics``.

Every probe runs through *run* (:func:`remote.dispatch.run_on_volume`) and
finds local tools with *which* (:func:`shutil.which`), unless a test injects
fakes.
"""

import shutil
from collections.abc import Collection
from typing import assert_never

from nbkp.config import LocalVolume, MountEngineName, RemoteVolume, Volume
from nbkp.disks import (
    MountObservation,
    MountToolCapabilities,
    engine_of,
    probe_mount_tools,
    read_drive,
)
from nbkp.fsprotocol import VOLUME_SENTINEL
from nbkp.preflight.snapshot_checks import (
    check_btrfs_mount_option,
    is_btrfs_filesystem,
    may_refuse_colons,
    probe_filesystem_type,
    probe_reflink_support,
    supports_hard_links,
)
from nbkp.preflight.status.ssh import (
    LINUX,
    HostToolCapabilities,
    SshEndpointDiagnostics,
)
from nbkp.preflight.status.volume import VolumeCapabilities, VolumeDiagnostics
from nbkp.remote.dispatch import (
    VolumeCommandRunner,
    WhichFn,
    check_command_available,
    run_on_volume,
)
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.remote.errors import describe_error, is_auth_error, ssh_connection_errors
from nbkp.remote.probes import (
    VolumeReadError,
    check_file_exists,
)
from nbkp.syncengine.engines import version_command
from nbkp.syncengine.rsync.health import check_rsync_version
from nbkp.syncengine.versions import Version, parse_version


def observe_ssh_endpoint(
    volume: Volume,
    resolved_endpoints: ResolvedEndpoints,
    *,
    mount_engines: Collection[MountEngineName] = (),
    programs: Collection[str] = (),
    versioned_programs: Collection[str] = (),
    run: VolumeCommandRunner = run_on_volume,
    which: WhichFn = shutil.which,
) -> SshEndpointDiagnostics:
    """
    Observe the SSH endpoint *volume* is reached through.

    Uses *volume* as the dispatch target for running commands on the host.
    For local volumes, commands run locally (implicit localhost endpoint).
    For remote volumes, commands run over SSH via the resolved endpoint.

    *mount_engines* are those of the volumes on this host. *programs* are those that
    syncs need on it, and *versioned_programs* those among them whose version matters.
    """
    resolved = resolved_endpoints
    match volume:
        case LocalVolume():
            return _observe_ssh_endpoint_local(
                volume,
                resolved,
                mount_engines=mount_engines,
                programs=programs,
                versioned_programs=versioned_programs,
                run=run,
                which=which,
            )
        case RemoteVolume():
            return _observe_ssh_endpoint_remote(
                volume,
                resolved,
                mount_engines=mount_engines,
                programs=programs,
                versioned_programs=versioned_programs,
                run=run,
                which=which,
            )


def _observe_ssh_endpoint_local(
    volume: LocalVolume,
    resolved_endpoints: ResolvedEndpoints,
    *,
    mount_engines: Collection[MountEngineName],
    programs: Collection[str],
    versioned_programs: Collection[str],
    run: VolumeCommandRunner,
    which: WhichFn,
) -> SshEndpointDiagnostics:
    host_tools = _probe_host_tools(
        volume,
        resolved_endpoints,
        programs=programs,
        versioned_programs=versioned_programs,
        run=run,
        which=which,
    )
    mount_tools = (
        probe_mount_tools(
            mount_engines,
            volume,
            resolved_endpoints,
            run=run,
            which=which,
        )
        if mount_engines
        else None
    )
    return SshEndpointDiagnostics(
        host_tools=host_tools,
        mount_tools=mount_tools,
    )


def _observe_ssh_endpoint_remote(
    volume: RemoteVolume,
    resolved_endpoints: ResolvedEndpoints,
    *,
    mount_engines: Collection[MountEngineName],
    programs: Collection[str],
    versioned_programs: Collection[str],
    run: VolumeCommandRunner,
    which: WhichFn,
) -> SshEndpointDiagnostics:
    """
    Observe a remote volume's SSH endpoint.

    The first probe asks which system the host runs, and tests the connection too. On
    another one than Linux, nothing else is probed: its tools would have the same names
    and take other options.

    A connection failure (then, or during a later probe if the host drops after the
    first one) marks the host unreachable (or auth-failed) and records the cause; any
    other exception is a bug and propagates.
    """
    if volume.slug not in resolved_endpoints:
        return SshEndpointDiagnostics(location_excluded=True)
    try:
        remote_os = _probe_os(volume, resolved_endpoints, run)
        if remote_os != LINUX:
            return SshEndpointDiagnostics(ssh_reachable=True, remote_os=remote_os)
        return SshEndpointDiagnostics(
            ssh_reachable=True,
            remote_os=remote_os,
            host_tools=_probe_host_tools(
                volume,
                resolved_endpoints,
                programs=programs,
                versioned_programs=versioned_programs,
                run=run,
                which=which,
            ),
            mount_tools=(
                probe_mount_tools(
                    mount_engines,
                    volume,
                    resolved_endpoints,
                    run=run,
                    which=which,
                )
                if mount_engines
                else None
            ),
        )
    except ssh_connection_errors() as e:
        return unreachable_diagnostics(e)


def _probe_os(
    volume: RemoteVolume,
    resolved_endpoints: ResolvedEndpoints,
    run: VolumeCommandRunner,
) -> str:
    """Return the name of the system the host runs, empty when it has no ``uname``."""
    result = run(["uname", "-s"], volume, resolved_endpoints, idempotent=True)
    return result.stdout.strip() if result.returncode == 0 else ""


def unreachable_diagnostics(error: BaseException) -> SshEndpointDiagnostics:
    """
    Return the diagnostics of an SSH endpoint the connection failed on with *error*.

    Marks it unreachable, and records whether the host refused authentication and the
    error's first line.
    """
    return SshEndpointDiagnostics(
        ssh_reachable=False,
        ssh_auth_failed=is_auth_error(error),
        ssh_error=describe_error(error),
    )


def _probe_host_tools(
    volume: Volume,
    resolved_endpoints: ResolvedEndpoints,
    *,
    programs: Collection[str],
    versioned_programs: Collection[str],
    run: VolumeCommandRunner,
    which: WhichFn,
) -> HostToolCapabilities:
    """
    Probe the host tools, and the *programs* that syncs need.

    On a remote host, the connection can still fail: the caller catches the exception.
    """

    def available(command: str) -> bool:
        return check_command_available(
            volume,
            command,
            resolved_endpoints,
            run=run,
            which=which,
        )

    missing = tuple(p for p in programs if not available(p))
    has_rsync = available("rsync")
    rsync_version_ok = (
        check_rsync_version(volume, resolved_endpoints, run=run) if has_rsync else False
    )
    has_btrfs = available("btrfs")
    has_stat = available("stat")
    has_findmnt = available("findmnt")
    has_zfs = available("zfs")
    return HostToolCapabilities(
        has_rsync=has_rsync,
        rsync_version_ok=rsync_version_ok,
        has_btrfs=has_btrfs,
        has_stat=has_stat,
        has_findmnt=has_findmnt,
        has_zfs=has_zfs,
        missing_programs=missing,
        program_versions={
            program: version
            for program in versioned_programs
            if program not in missing
            and (version := _probe_version(program, volume, resolved_endpoints, run))
            is not None
        },
    )


def _probe_version(
    program: str,
    volume: Volume,
    resolved_endpoints: ResolvedEndpoints,
    run: VolumeCommandRunner,
) -> Version | None:
    """Return the version of *program* on the host of *volume*, if it tells."""
    result = run(version_command(program), volume, resolved_endpoints, idempotent=True)
    return parse_version(result.stdout) if result.returncode == 0 else None


def observe_volume(
    volume: Volume,
    host_tools: HostToolCapabilities,
    *,
    resolved_endpoints: ResolvedEndpoints,
    mount_tools: MountToolCapabilities | None = None,
    mount_observation: MountObservation | None = None,
    platform: str,
    run: VolumeCommandRunner = run_on_volume,
) -> VolumeDiagnostics:
    """
    Observe a volume whose SSH endpoint is active.

    Called only when the SSH endpoint is active. SSH reachability and location exclusion
    are handled at the SSH endpoint level.

    *host_tools* and *mount_tools* come from the SSH endpoint observation;
    *platform* is the orchestrator's ``sys.platform``.
    """
    resolved = resolved_endpoints
    sentinel_exists, sentinel_unreadable = _probe_volume_sentinel(
        volume,
        resolved,
        run=run,
    )
    caps = (
        check_volume_capabilities(
            volume,
            host_tools,
            resolved_endpoints=resolved,
            mount_tools=mount_tools,
            mount_observation=mount_observation,
            platform=platform,
            run=run,
        )
        if sentinel_exists
        else _sentinel_only_capabilities(
            volume,
            mount_tools,
            resolved,
            mount_observation,
            run=run,
        )
    )
    return VolumeDiagnostics(
        capabilities=caps,
        sentinel_unreadable=sentinel_unreadable,
        # Without its tools, the errors of the host say what is missing.
        drive=read_drive(volume, resolved, run=run)
        if _has_drive_tools(volume, mount_tools)
        else None,
    )


def _has_drive_tools(volume: Volume, tools: MountToolCapabilities | None) -> bool:
    """Return whether what compares the volume with the config is not missing."""
    if volume.mount is None or tools is None:
        return True
    match volume.mount.engine:
        case "udisks":
            needed = (tools.has_lsblk, tools.has_udevadm)
        case "apfs" | "disk-image":
            needed = (tools.has_diskutil,)
        case "veracrypt":
            needed = (tools.has_diskutil, tools.has_veracrypt)
        case "gocryptfs":
            needed = (tools.has_gocryptfs, tools.has_findmnt)
        case "fscrypt":
            needed = (tools.has_fscrypt, tools.fscrypt_set_up)
        case _:
            assert_never(volume.mount)
    return False not in needed


def _probe_volume_sentinel(
    volume: Volume,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner,
) -> tuple[bool, str | None]:
    """Return whether the volume sentinel exists, and why that is unknown if it is."""
    try:
        return (_volume_sentinel_exists(volume, resolved_endpoints, run=run), None)
    except VolumeReadError as e:
        return (False, e.detail)


def _volume_sentinel_exists(
    volume: Volume,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner,
) -> bool:
    """
    Return whether the volume's sentinel exists.

    A mount-managed volume with no declared path that is not yet mounted has no knowable
    location: treated as sentinel-missing (inactive).

    For a remote volume, SSH reachability has already been verified at the
    SSH endpoint level. Raises :class:`VolumeReadError` when the sentinel's
    presence cannot be told (see :func:`check_file_exists`).
    """
    return volume.path is not None and check_file_exists(
        volume,
        f"{volume.path}/{VOLUME_SENTINEL}",
        resolved_endpoints,
        run=run,
    )


def check_volume_capabilities(
    volume: Volume,
    host_tools: HostToolCapabilities,
    *,
    resolved_endpoints: ResolvedEndpoints,
    mount_tools: MountToolCapabilities | None = None,
    mount_observation: MountObservation | None = None,
    platform: str,
    run: VolumeCommandRunner = run_on_volume,
) -> VolumeCapabilities:
    """
    Compute volume-level capabilities once per active volume.

    Host-level tool availability (rsync, btrfs, stat, findmnt) comes
    from *host_tools* (probed at the SSH endpoint level).  This function
    probes only volume-specific filesystem properties; *platform* (the
    orchestrator's ``sys.platform``) decides how a local volume's filesystem
    type is probed.
    """
    resolved = resolved_endpoints
    fs_type = (
        probe_filesystem_type(volume, resolved, platform=platform, run=run)
        if host_tools.has_stat
        else None
    )
    is_btrfs = is_btrfs_filesystem(fs_type) if host_tools.has_stat else False
    hardlink_supported = supports_hard_links(fs_type)
    btrfs_user_subvol_rm = (
        check_btrfs_mount_option(volume, "user_subvol_rm_allowed", resolved, run=run)
        if host_tools.has_findmnt and is_btrfs is True
        else False
    )

    mount_caps = (
        engine_of(volume.mount).check(
            volume,
            resolved,
            tools=mount_tools,
            observation=mount_observation,
            run=run,
        )
        if volume.mount is not None
        else None
    )

    return VolumeCapabilities(
        sentinel_exists=True,
        is_btrfs_filesystem=is_btrfs,
        hardlink_supported=hardlink_supported,
        reflink_supported=probe_reflink_support(volume, fs_type, resolved, run=run),
        btrfs_user_subvol_rm=btrfs_user_subvol_rm,
        may_refuse_colons=may_refuse_colons(volume, fs_type, platform=platform),
        filesystem_type=fs_type,
        mount=mount_caps,
    )


def _sentinel_only_capabilities(
    volume: Volume,
    mount_tools: MountToolCapabilities | None,
    resolved_endpoints: ResolvedEndpoints,
    mount_observation: MountObservation | None = None,
    *,
    run: VolumeCommandRunner,
) -> VolumeCapabilities:
    """
    Minimal capabilities for a reachable volume whose sentinel is missing.

    Only ``sentinel_exists`` is meaningful; the remaining fields are
    not probed and carry safe defaults.  Mount status is still probed
    when the volume has mount config — mount state is independent of
    the sentinel and represents a prerequisite for it (the drive must
    be mounted before the sentinel can exist).
    """
    mount_caps = (
        engine_of(volume.mount).check(
            volume,
            resolved_endpoints,
            tools=mount_tools,
            observation=mount_observation,
            run=run,
        )
        if volume.mount is not None
        else None
    )
    return VolumeCapabilities(
        sentinel_exists=False,
        is_btrfs_filesystem=False,
        hardlink_supported=True,
        reflink_supported=False,
        btrfs_user_subvol_rm=False,
        mount=mount_caps,
    )
