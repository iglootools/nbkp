"""Where a sync engine reads and writes under a sync endpoint."""

from nbkp.config import LocalVolume, RemoteVolume, SyncEndpoint, resolve_endpoint_path
from nbkp.fsprotocol import LATEST_LINK


def resolve_source_path(
    volume: LocalVolume | RemoteVolume,
    source: SyncEndpoint,
) -> str:
    """
    Return the path an engine reads the source from.

    When the source endpoint has snapshots configured (btrfs or hard-link), that is the
    ``latest/`` directory rather than the endpoint's own. For hard-link snapshots,
    ``latest`` is a symlink: rsync's trailing slash causes it to follow the symlink and
    copy the target's contents.
    """
    base = resolve_endpoint_path(volume, source.subdir)
    if source.snapshot_mode != "none":
        return f"{base}/{LATEST_LINK}"
    else:
        return base
