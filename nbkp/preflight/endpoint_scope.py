"""
Which SSH endpoints preflight probes, and through which volume.

Pure decisions from the config, the sync selection, the excluded locations and
the endpoints resolution chose: no host is contacted here. :mod:`.checks` probes
the endpoints these functions pick.

- A needed volume's endpoint is probed through that volume
  (:func:`volumes_by_ssh_endpoint`), under the endpoint resolution chose for it.
- A location-excluded volume's candidates are reported as excluded, never probed
  (:func:`excluded_endpoints`).
- The other endpoints (bastions, unselected alternates, endpoints no volume uses)
  get a reachability probe of their own (:func:`standalone_candidates`,
  :func:`standalone_endpoints`); under ``--sync``, only those the selected volumes
  may be reached through.
"""

from collections.abc import Collection

from nbkp.config import (
    LOCAL_HOST_SLUG,
    Config,
    LocalVolume,
    RemoteVolume,
    SshEndpointSlug,
    SyncSlug,
    Volume,
    VolumeSlug,
)
from nbkp.remote.endpoints import ResolvedEndpoints, location_excluded
from nbkp.remote.resolution import (
    endpoint_location_excluded,
)


def standalone_candidates(
    config: Config,
    needed_volumes: set[VolumeSlug],
    only_syncs: list[SyncSlug] | None,
    exclude_locations: Collection[str],
) -> set[SshEndpointSlug]:
    """
    Endpoints worth a reachability probe of their own.

    Every endpoint, or under *only_syncs* those the selected volumes may be
    reached through (candidates and their proxy hops); never one at an
    excluded location, which nothing is meant to contact.
    """
    scope = (
        _endpoints_of_volumes(config, needed_volumes)
        if only_syncs is not None
        else set(config.ssh_endpoints)
    )
    return {
        slug
        for slug in scope
        if not endpoint_location_excluded(config.ssh_endpoints[slug], exclude_locations)
    }


def standalone_endpoints(
    candidates: set[SshEndpointSlug],
    volume_endpoints: Collection[SshEndpointSlug],
) -> list[SshEndpointSlug]:
    """SSH endpoints probed for reachability only (sorted)."""
    return sorted(candidates - set(volume_endpoints))


def _endpoints_of_volumes(
    config: Config,
    volume_slugs: set[VolumeSlug],
) -> set[SshEndpointSlug]:
    candidates = {
        slug
        for vol in (config.volumes[v] for v in volume_slugs)
        if isinstance(vol, RemoteVolume)
        for slug in (vol.ssh_endpoints or [vol.ssh_endpoint])
    }
    return _with_proxy_hops(config, candidates)


def _with_proxy_hops(
    config: Config,
    slugs: set[SshEndpointSlug],
) -> set[SshEndpointSlug]:
    """*slugs* plus every bastion they jump through, transitively."""
    hops = {
        hop for slug in slugs for hop in config.ssh_endpoints[slug].proxy_jump_chain
    } - slugs
    return slugs | _with_proxy_hops(config, hops) if hops else slugs


def volumes_by_ssh_endpoint(
    config: Config,
    needed_volumes: set[VolumeSlug],
    resolved_endpoints: ResolvedEndpoints,
) -> dict[SshEndpointSlug, list[VolumeSlug]]:
    """
    Group needed, reachable volume slugs by the SSH endpoint resolved for them.

    Sorted, stable.
    """
    pairs = sorted(
        (ssh_endpoint_slug(config.volumes[v], resolved_endpoints), v)
        for v in needed_volumes
        if not location_excluded(config.volumes[v], resolved_endpoints)
    )
    return {
        ssh_slug: [v for s, v in pairs if s == ssh_slug]
        for ssh_slug in dict.fromkeys(s for s, _ in pairs)
    }


def excluded_endpoints(
    config: Config,
    needed_volumes: set[VolumeSlug],
    resolved_endpoints: ResolvedEndpoints,
) -> list[SshEndpointSlug]:
    """
    Candidate endpoints of the needed volumes excluded by location (sorted).

    Resolution excludes a volume only when every candidate is at an excluded
    location, so each of them is reported as excluded. A primary
    ``ssh-endpoint`` that ``ssh-endpoints`` leaves out is not a candidate: it
    stays free for the standalone reachability probe.
    """
    return sorted(
        {
            slug
            for vol in (config.volumes[v] for v in needed_volumes)
            if isinstance(vol, RemoteVolume)
            and location_excluded(vol, resolved_endpoints)
            for slug in vol.endpoint_candidates
        },
    )


def ssh_endpoint_slug(
    volume: Volume,
    resolved_endpoints: ResolvedEndpoints,
) -> SshEndpointSlug:
    """Return the endpoint resolution chose for *volume*, else its primary."""
    match volume:
        case LocalVolume():
            return LOCAL_HOST_SLUG
        case RemoteVolume() if volume.slug in resolved_endpoints:
            return resolved_endpoints[volume.slug].server.slug
        case RemoteVolume():
            return volume.ssh_endpoint
