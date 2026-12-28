"""Where a sync engine reads and writes under a sync endpoint."""

import posixpath

from nbkp.config import (
    Config,
    LocalVolume,
    RemoteVolume,
    SyncEndpoint,
    SyncEndpointSlug,
    resolve_endpoint_path,
)
from nbkp.fsprotocol import LATEST_LINK


def resolve_source_path(
    volume: LocalVolume | RemoteVolume,
    source: SyncEndpoint,
) -> str:
    """
    Return the path an engine reads the source from.

    When the source endpoint has snapshots, whichever engine takes them, that is the
    ``latest/`` directory rather than the endpoint's own. For hard-link snapshots,
    ``latest`` is a symlink: rsync's trailing slash causes it to follow the symlink and
    copy the target's contents.
    """
    base = resolve_endpoint_path(volume, source.subdir)
    if source.snapshot_mode != "none":
        return f"{base}/{LATEST_LINK}"
    else:
        return base


def resolve_destination_path(
    slug: SyncEndpointSlug,
    config: Config,
    dest_suffix: str | None,
) -> str:
    """
    Return the path an engine writes to for the sync endpoint *slug*.

    *dest_suffix* is where below the endpoint a snapshot mode has it write.
    """
    destination = config.sync_endpoints[slug]
    base = resolve_endpoint_path(
        config.volumes[destination.volume],
        destination.subdir,
    )
    return posixpath.join(base, dest_suffix) if dest_suffix is not None else base
