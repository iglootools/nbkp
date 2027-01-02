"""Per-sync facts shared by the preflight and step builders."""

from dataclasses import dataclass

from nbkp.config import (
    Config,
    InPlaceSnapshotSyncConfig,
    LocalVolume,
    RemoteVolume,
    RetentionConfig,
    RsyncSyncConfig,
    SyncEndpoint,
    SyncSlug,
    VolumeSlug,
    join_subdir,
)
from nbkp.fsprotocol import LATEST_LINK, SNAPSHOTS_DIR
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.sh.places import KnownPlaces
from nbkp.snapshotengine.common import captured_subdir


@dataclass(frozen=True)
class SyncSpec:
    """
    Everything needed to emit shell code for one sync.

    Paths are the effective paths baked into the script (possibly
    relative to ``NBKP_SCRIPT_DIR`` placeholders for local volumes).
    """

    slug: SyncSlug
    sync: RsyncSyncConfig | InPlaceSnapshotSyncConfig
    config: Config
    src_ep: SyncEndpoint
    dst_ep: SyncEndpoint
    src_vol: LocalVolume | RemoteVolume
    dst_vol: LocalVolume | RemoteVolume
    src_vol_path: str
    dst_vol_path: str
    src_path: str
    dst_path: str
    has_upstream: bool
    platform: str
    resolved_endpoints: ResolvedEndpoints
    places: KnownPlaces

    @property
    def snapshots_dir(self) -> str:
        """Return the destination's snapshots directory."""
        return f"{self.dst_path}/{SNAPSHOTS_DIR}"

    @property
    def captured_dir(self) -> str:
        """Return what a snapshot captures: ``staging/``, or the source itself."""
        return join_subdir(self.dst_vol_path, captured_subdir(self.dst_ep))

    @property
    def dst_latest(self) -> str:
        """Return the path of the destination's ``latest`` symlink."""
        return f"{self.dst_path}/{LATEST_LINK}"

    @property
    def retention_rules(self) -> RetentionConfig | None:
        """Return which snapshots the destination keeps; ``None`` keeps all."""
        return self.dst_ep.retention_rules


def build_sync_spec(
    sync: RsyncSyncConfig | InPlaceSnapshotSyncConfig,
    config: Config,
    vol_paths: dict[VolumeSlug, str],
    resolved_endpoints: ResolvedEndpoints,
    platform: str,
    *,
    places: KnownPlaces,
) -> SyncSpec:
    """
    Return the :class:`SyncSpec` of *sync*.

    *vol_paths* maps each volume slug to the path baked into the script for it.
    """
    src_ep = config.sync_endpoints[sync.source]
    dst_ep = config.sync_endpoints[sync.destination]
    return SyncSpec(
        slug=sync.slug,
        sync=sync,
        config=config,
        src_ep=src_ep,
        dst_ep=dst_ep,
        src_vol=config.volumes[src_ep.volume],
        dst_vol=config.volumes[dst_ep.volume],
        src_vol_path=vol_paths[src_ep.volume],
        dst_vol_path=vol_paths[dst_ep.volume],
        src_path=join_subdir(vol_paths[src_ep.volume], src_ep.subdir),
        dst_path=join_subdir(vol_paths[dst_ep.volume], dst_ep.subdir),
        has_upstream=any(
            s.enabled and s.destination == sync.source for s in config.syncs.values()
        ),
        platform=platform,
        resolved_endpoints=resolved_endpoints,
        places=places,
    )
