"""Shared builders for the sync runner tests: statuses, configs, a fixed clock."""

from datetime import UTC, datetime
from typing import Any, cast

from nbkp.config import (
    Config,
    LocalVolume,
    RemoteVolume,
    RsyncSyncConfig,
    SnapshotsConfig,
    SshEndpoint,
    SyncConfig,
    SyncSlug,
    Volume,
    VolumeSlug,
)
from nbkp.preflight import (
    DestinationEndpointDiagnostics,
    DestinationEndpointErrorKind,
    DestinationEndpointStatus,
    SourceEndpointDiagnostics,
    SourceEndpointErrorKind,
    SourceEndpointStatus,
    SshEndpointDiagnostics,
    SshEndpointErrorKind,
    SshEndpointStatus,
    SyncErrorKind,
    SyncStatus,
    VolumeCapabilities,
    VolumeDiagnostics,
    VolumeErrorKind,
    VolumeStatus,
)
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.remote.resolution import resolve_all_endpoints
from nbkp.sync import RunOptions, SyncResult, run_all_syncs
from nbkp.sync.orchestration import plan_syncs
from tests.fakes import refuse_rsync, refuse_volume_command
from tests.fixtures.config import rsync_sync, two_volume_config

FIXED_NOW = datetime(2026, 3, 6, 14, 30, 0, tzinfo=UTC)
# The snapshot a real run names from FIXED_NOW on a remote destination.
NEW_SNAPSHOT_NAME = "2026-03-06T14:30:00.000Z"


def run_syncs(
    config: Config,
    sync_statuses: dict[SyncSlug, SyncStatus],
    **kwargs: Any,  # noqa: ANN401 -- RunOptions fields and run_all_syncs callbacks
) -> list[SyncResult]:
    """
    run_all_syncs with a fixed clock and platform.

    Pass ``rsync=`` and ``run_command=`` fakes (``tests.fakes``) for any sync
    that is attempted: the defaults fail the test on the first rsync or command,
    so a sync that was meant to be skipped can never reach the real ones.
    """
    callbacks = {k: v for k, v in kwargs.items() if k in _CALLBACKS}
    options: dict[str, Any] = {
        "rsync": refuse_rsync,
        "run_command": refuse_volume_command,
        **{k: v for k, v in kwargs.items() if k not in _CALLBACKS},
    }
    # Planning builds each sync's rsync command, which needs its remote endpoints.
    resolved_endpoints = cast(
        "ResolvedEndpoints",
        options.pop("resolved_endpoints", resolve_all_endpoints(config)),
    )
    run_options = RunOptions(
        clock=lambda: FIXED_NOW,
        platform="linux",
        resolved_endpoints=resolved_endpoints,
        **options,
    )
    return run_all_syncs(
        config,
        sync_statuses,
        run_options,
        plan_syncs(config, sync_statuses, run_options),
        **callbacks,
    )


_CALLBACKS = frozenset({"on_sync_output", "on_sync_start", "on_sync_end"})


def active_ssh_status() -> SshEndpointStatus:
    return SshEndpointStatus(
        slug="localhost",
        diagnostics=SshEndpointDiagnostics(),
        errors=[],
    )


def inactive_ssh_status() -> SshEndpointStatus:
    return SshEndpointStatus(
        slug="localhost",
        diagnostics=SshEndpointDiagnostics(ssh_reachable=False),
        errors=[SshEndpointErrorKind.UNREACHABLE],
    )


def active_vol_status(name: str, vol: Volume) -> VolumeStatus:
    return VolumeStatus(
        slug=name,
        config=vol,
        ssh_endpoint_status=active_ssh_status(),
        diagnostics=VolumeDiagnostics(
            capabilities=VolumeCapabilities(
                sentinel_exists=True,
                is_btrfs_filesystem=False,
                hardlink_supported=True,
                reflink_supported=False,
                btrfs_user_subvol_rm=False,
            ),
        ),
        errors=[],
    )


def inactive_vol_status(name: str, vol: Volume) -> VolumeStatus:
    return VolumeStatus(
        slug=name,
        config=vol,
        ssh_endpoint_status=inactive_ssh_status(),
        diagnostics=None,
        errors=[VolumeErrorKind.SSH_ENDPOINT_INACTIVE],
    )


def active_src_ep_status(
    config: Config,
    sync: SyncConfig,
) -> SourceEndpointStatus:
    ep = config.source_endpoint(sync)
    assert ep is not None
    vol = config.volumes[ep.volume]
    return SourceEndpointStatus(
        endpoint_slug=ep.slug,
        volume_status=active_vol_status(ep.volume, vol),
        diagnostics=SourceEndpointDiagnostics(
            endpoint_slug=ep.slug,
            sentinel_exists=True,
        ),
        errors=[],
    )


def active_dst_ep_status(
    config: Config,
    sync: RsyncSyncConfig,
) -> DestinationEndpointStatus:
    ep = config.destination_endpoint(sync)
    vol = config.volumes[ep.volume]
    return DestinationEndpointStatus(
        endpoint_slug=ep.slug,
        volume_status=active_vol_status(ep.volume, vol),
        diagnostics=DestinationEndpointDiagnostics(
            endpoint_slug=ep.slug,
            sentinel_exists=True,
            endpoint_writable=True,
        ),
        errors=[],
    )


def inactive_src_ep_status(
    config: Config,
    sync: RsyncSyncConfig,
) -> SourceEndpointStatus:
    ep = config.source_endpoint(sync)
    vol = config.volumes[ep.volume]
    return SourceEndpointStatus(
        endpoint_slug=ep.slug,
        volume_status=inactive_vol_status(ep.volume, vol),
        diagnostics=None,
        errors=[SourceEndpointErrorKind.VOLUME_INACTIVE],
    )


def inactive_dst_ep_status(
    config: Config,
    sync: RsyncSyncConfig,
) -> DestinationEndpointStatus:
    ep = config.destination_endpoint(sync)
    vol = config.volumes[ep.volume]
    return DestinationEndpointStatus(
        endpoint_slug=ep.slug,
        volume_status=inactive_vol_status(ep.volume, vol),
        diagnostics=None,
        errors=[DestinationEndpointErrorKind.VOLUME_INACTIVE],
    )


def make_local_config() -> Config:
    _, config = two_volume_config(
        src=LocalVolume(slug="src", path="/src"),
        dst=LocalVolume(slug="dst", path="/dst"),
    )
    return config


def make_snapshot_config(snapshots: SnapshotsConfig | None = None) -> Config:
    """
    Local source, destination ``/dst`` keeping *snapshots* on a remote host.

    Remote, so every destination operation — including the ``latest``
    symlink, which is a local filesystem call on a local volume — goes
    through the injected command runner.
    """
    _, config = two_volume_config(
        src=LocalVolume(slug="src", path="/src"),
        dst=RemoteVolume(slug="dst", ssh_endpoint="nas", path="/dst"),
        ssh_endpoints=[SshEndpoint(slug="nas", host="nas.local")],
        dst_snapshots=snapshots,
    )
    return config


def make_remote_same_server_btrfs_config() -> Config:
    _, config = two_volume_config(
        src=RemoteVolume(slug="src", ssh_endpoint="server", path="/data"),
        dst=RemoteVolume(slug="dst", ssh_endpoint="server", path="/backup"),
        ssh_endpoints=[SshEndpoint(slug="server", host="nas.local", user="backup")],
        dst_snapshots=SnapshotsConfig(engine="btrfs"),
    )
    return config


def active_statuses(
    config: Config,
) -> tuple[dict[VolumeSlug, VolumeStatus], dict[SyncSlug, SyncStatus]]:
    sync_statuses = {
        name: SyncStatus(
            slug=name,
            config=sync,
            source_endpoint_status=active_src_ep_status(
                config,
                rsync_sync(config, name),
            ),
            destination_endpoint_status=active_dst_ep_status(
                config,
                rsync_sync(config, name),
            ),
            errors=[],
        )
        for name, sync in config.syncs.items()
    }
    return {}, sync_statuses


def inactive_statuses(
    config: Config,
) -> tuple[dict[VolumeSlug, VolumeStatus], dict[SyncSlug, SyncStatus]]:
    sync_statuses = {
        name: SyncStatus(
            slug=name,
            config=sync,
            source_endpoint_status=inactive_src_ep_status(
                config,
                rsync_sync(config, name),
            ),
            destination_endpoint_status=inactive_dst_ep_status(
                config,
                rsync_sync(config, name),
            ),
            errors=[
                SyncErrorKind.SOURCE_ENDPOINT_INACTIVE,
                SyncErrorKind.DESTINATION_ENDPOINT_INACTIVE,
            ],
        )
        for name, sync in config.syncs.items()
    }
    return {}, sync_statuses


def latest_refused(result: SyncResult) -> str | None:
    """Return the latest snapshot a sync's new one would not have come after."""
    failure = result.snapshot_failure
    return failure.latest if failure is not None else None
