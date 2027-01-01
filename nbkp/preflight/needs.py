"""
What the config says each host needs: the tools and programs its syncs and volumes use.

A host is given as the volumes on it. Only the config is read, never the host.
"""

from collections.abc import Mapping

from nbkp.config import (
    Config,
    MountEngineName,
    RsyncSyncConfig,
    SyncConfig,
    SyncEndpoint,
    SyncSlug,
    UdisksMountConfig,
    VeraCryptEncryptionConfig,
    VolumeSlug,
)
from nbkp.preflight.status.ssh import SshEndpointToolNeeds
from nbkp.syncengine.engines import (
    minimum_versions,
    optional_programs,
    required_programs,
)


def _endpoints_on(
    config: Config,
    vol_slugs: list[VolumeSlug],
    syncs: Mapping[SyncSlug, SyncConfig],
) -> list[SyncEndpoint]:
    """
    Endpoints of the enabled syncs on *vol_slugs*.

    A disabled sync never runs, so its tools must not be required: that
    would make the enabled syncs sharing the host fatal.
    """
    return [
        ep
        for sync in syncs.values()
        if sync.enabled
        for ep in config.endpoints_of(sync)
        if ep.volume in vol_slugs
    ]


def _syncs_on(
    config: Config,
    vol_slugs: list[VolumeSlug],
    syncs: Mapping[SyncSlug, SyncConfig],
) -> list[SyncConfig]:
    """Return the enabled syncs with an endpoint on *vol_slugs*."""
    return [
        sync
        for sync in syncs.values()
        if sync.enabled
        and any(ep.volume in vol_slugs for ep in config.endpoints_of(sync))
    ]


def programs_on(
    config: Config,
    vol_slugs: list[VolumeSlug],
    syncs: Mapping[SyncSlug, SyncConfig],
) -> tuple[str, ...]:
    """Return the programs that syncs need on the host of *vol_slugs*."""
    return tuple(
        dict.fromkeys(
            program
            for sync in _syncs_on(config, vol_slugs, syncs)
            for program in required_programs(sync, config)
        ),
    )


def optional_programs_on(
    config: Config,
    vol_slugs: list[VolumeSlug],
    syncs: Mapping[SyncSlug, SyncConfig],
) -> tuple[str, ...]:
    """Return the programs that syncs on *vol_slugs* may need, and can do without."""
    return tuple(
        dict.fromkeys(
            program
            for sync in _syncs_on(config, vol_slugs, syncs)
            for program in optional_programs(sync)
        ),
    )


def versioned_programs_on(
    config: Config,
    vol_slugs: list[VolumeSlug],
    syncs: Mapping[SyncSlug, SyncConfig],
) -> tuple[str, ...]:
    """Return those of the programs they need whose version matters to some sync."""
    return tuple(
        dict.fromkeys(
            program
            for sync in _syncs_on(config, vol_slugs, syncs)
            for program in minimum_versions(sync)
        ),
    )


def mount_engines_on(
    config: Config,
    vol_slugs: list[VolumeSlug],
) -> frozenset[MountEngineName]:
    """Return the mount engines of *vol_slugs*, which are on one host."""
    return frozenset(
        mount.engine
        for slug in vol_slugs
        if (mount := config.volumes[slug].mount) is not None
    )


def tool_needs_on(
    config: Config,
    vol_slugs: list[VolumeSlug],
    syncs: Mapping[SyncSlug, SyncConfig],
) -> SshEndpointToolNeeds:
    """Return which of nbkp's own tools the host of *vol_slugs* needs."""
    endpoints = _endpoints_on(config, vol_slugs, syncs)
    btrfs_volumes = {ep.volume for ep in endpoints if ep.snapshot_mode == "btrfs"}
    udisks_mounts = {
        slug: mount
        for slug in vol_slugs
        if isinstance(mount := config.volumes[slug].mount, UdisksMountConfig)
    }
    host_syncs = _syncs_on(config, vol_slugs, syncs)
    return SshEndpointToolNeeds(
        has_rsync_syncs=not host_syncs
        or any(isinstance(sync, RsyncSyncConfig) for sync in host_syncs),
        snapshot_engines=frozenset(
            ep.snapshots.engine for ep in endpoints if ep.snapshots is not None
        ),
        mount_engines=mount_engines_on(config, vol_slugs),
        # A drive that udisks mounts backing a btrfs-snapshot endpoint is on
        # btrfs and wants the udisks btrfs module.
        has_btrfs_mount=bool(udisks_mounts.keys() & btrfs_volumes),
        has_veracrypt_mount=any(
            isinstance(mount.encryption, VeraCryptEncryptionConfig)
            for mount in udisks_mounts.values()
        ),
        has_lvm_mount=any(
            mount.logical_volume is not None for mount in udisks_mounts.values()
        ),
        has_inner_partition=any(
            mount.volume_uuid is not None for mount in udisks_mounts.values()
        ),
    )
