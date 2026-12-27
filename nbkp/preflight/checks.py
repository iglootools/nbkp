"""
Sync check orchestration.

Composes SSH endpoint diagnostics, volume diagnostics, endpoint
diagnostics, and capabilities into the entry point ``check_all_syncs``.

Five-phase check hierarchy (each level gates the next):

1. **SSH endpoints** — ``SshEndpointDiagnostics`` (observation) →
   ``SshEndpointStatus`` (interpretation via
   ``SshEndpointStatus.from_diagnostics``)
2. **Volumes** — ``VolumeDiagnostics`` (observation) →
   ``VolumeStatus`` (interpretation via
   ``VolumeStatus.from_diagnostics``)
3. **Sync endpoints** — ``SourceEndpointDiagnostics`` /
   ``DestinationEndpointDiagnostics`` (observation) →
   ``SourceEndpointStatus`` / ``DestinationEndpointStatus``
   (interpretation via ``from_diagnostics``)
4. **Services** — whether what a sync talks to outside the volumes answers
5. **Syncs** — ``SyncStatus`` (interpretation via
   ``SyncStatus.from_diagnostics``)

Which SSH endpoints phase 1 probes, and through which volume, is decided in
:mod:`.endpoint_scope`.
"""

import shutil
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from functools import partial

lazy import paramiko

from nbkp.config import (
    Config,
    LocalVolume,
    MountEngineName,
    RemoteVolume,
    RsyncSyncConfig,
    SshEndpoint,
    SyncConfig,
    SyncEndpoint,
    UdisksMountConfig,
    VeraCryptEncryptionConfig,
    Volume,
)
from nbkp.credentials import CredentialError, CredentialFn, is_prefetchable
from nbkp.disks import MountObservation
from nbkp.preflight.endpoint_checks import (
    observe_destination_endpoint,
    observe_source_endpoint,
)
from nbkp.preflight.endpoint_scope import (
    excluded_endpoints,
    ssh_endpoint_slug,
    standalone_candidates,
    standalone_endpoints,
    volumes_by_ssh_endpoint,
)
from nbkp.preflight.severity import PreflightErrorKind
from nbkp.preflight.ssh_checks import observe_standalone_endpoint
from nbkp.preflight.status.endpoint import (
    DestinationEndpointStatus,
    SourceEndpointStatus,
)
from nbkp.preflight.status.result import PreflightResult
from nbkp.preflight.status.ssh import (
    HostToolCapabilities,
    SshEndpointDiagnostics,
    SshEndpointErrorKind,
    SshEndpointStatus,
    SshEndpointToolNeeds,
)
from nbkp.preflight.status.sync import (
    ServiceDiagnostics,
    SyncStatus,
    missing_programs,
    outdated_programs,
)
from nbkp.preflight.status.volume import VolumeCapabilities, VolumeStatus
from nbkp.preflight.volume_checks import (
    observe_ssh_endpoint,
    observe_volume,
    unreachable_diagnostics,
)
from nbkp.remote.dispatch import VolumeCommandRunner, WhichFn, run_on_volume
from nbkp.remote.endpoints import ResolvedEndpoints, location_excluded
from nbkp.remote.errors import ssh_connection_errors
from nbkp.remote.resolution import (
    enrich_from_ssh_config,
    resolve_proxy_chain,
)
from nbkp.syncengine.engines import (
    check_service,
    has_service_check,
    minimum_versions,
    required_programs,
)
from nbkp.syncengine.rsync.command import (
    compares_permissions,
    may_ignore_permissions,
    without_permissions,
)


@dataclass(frozen=True)
class _Progress:
    """Progress callbacks; labels look like ``"vol:usb-backup"``."""

    on_start: Callable[[str], None] | None
    on_end: Callable[[str, Sequence[PreflightErrorKind]], None] | None

    def track[
        S: (
            SshEndpointStatus,
            VolumeStatus,
            SourceEndpointStatus,
            DestinationEndpointStatus,
            ServiceDiagnostics,
        ),
    ](self, label: str, run: Callable[[], S]) -> S:
        if self.on_start is not None:
            self.on_start(label)
        status = run()
        if self.on_end is not None:
            self.on_end(label, status.errors)
        return status


def check_all_syncs(
    config: Config,
    on_check_start: Callable[[str], None] | None = None,
    on_check_end: Callable[[str, Sequence[PreflightErrorKind]], None] | None = None,
    only_syncs: list[str] | None = None,
    *,
    resolved_endpoints: ResolvedEndpoints,
    platform: str,
    dry_run: bool = False,
    mount_observations: dict[str, MountObservation] | None = None,
    exclude_locations: Collection[str] = (),
    with_services: bool = True,
    credential_fn: CredentialFn | None = None,
    run: VolumeCommandRunner = run_on_volume,
    which: WhichFn = shutil.which,
    ssh_config: paramiko.SSHConfig | None = None,
) -> PreflightResult:
    """
    Check SSH endpoints, volumes, and syncs in staged passes.

    Five phases:
    1. SSH endpoints → ``ssh_endpoint_statuses`` (observation + interpretation)
    2. Volumes → ``volume_statuses`` (skip volumes on inactive SSH endpoints)
    3. Sync endpoints → statuses (skip endpoints on inactive volumes)
    4. What syncs talk to outside the volumes (skip syncs on inactive endpoints)
    5. Syncs → ``sync_statuses`` (pure computation)

    When *only_syncs* is given, only those syncs (and the
    volumes/endpoints they reference) are checked.  SSH endpoints at
    *exclude_locations* are never contacted. Without *with_services*, phase 4 is left
    out, for a command that only reads or prunes what earlier syncs wrote.
    *credential_fn* retrieves the credentials of the syncs, which are left unchecked
    without it.

    *resolved_endpoints* maps each remote volume to its endpoint
    (:func:`remote.resolution.resolve_all_endpoints`; ``{}`` for a local-only
    config): a remote volume missing from it is skipped as excluded by location.
    *platform* (``sys.platform``) is the orchestrator's OS, which decides how a
    local volume's filesystem type is probed.

    Progress callbacks use labels like ``"ssh:localhost"``,
    ``"vol:usb-backup"``, ``"src:photos-local"``, ``"dst:photos-backup"``,
    ``"sync:calendar"`` to describe what is being checked.

    Every probe runs through *run* and finds local tools with *which*
    (:func:`remote.dispatch.run_on_volume` and :func:`shutil.which` unless a
    test injects fakes); standalone endpoints are enriched from *ssh_config*
    (default: ``~/.ssh/config``).
    """
    resolved = resolved_endpoints
    progress = _Progress(on_check_start, on_check_end)
    syncs = _selected_syncs(config, only_syncs)
    needed_volumes = _needed_volumes(config, syncs, only_syncs)

    ssh_statuses = _check_ssh_endpoints(
        config,
        needed_volumes,
        syncs,
        resolved,
        standalone_candidates(config, needed_volumes, only_syncs, exclude_locations),
        progress=progress,
        host=_Host(run, which, partial(enrich_from_ssh_config, ssh_config=ssh_config)),
    )
    volume_statuses = _check_volumes(
        config,
        needed_volumes,
        ssh_statuses,
        resolved,
        mount_observations or {},
        progress=progress,
        platform=platform,
        run=run,
    )
    src_ep_statuses, dst_ep_statuses = _check_sync_endpoints(
        config,
        syncs,
        volume_statuses,
        resolved,
        progress,
        run=run,
    )
    services = _check_services(
        config,
        _syncs_with_a_check(config, syncs) if with_services else {},
        src_ep_statuses,
        dst_ep_statuses,
        resolved,
        progress=progress,
        credential_fn=credential_fn,
        run=run,
    )
    observed_volume_statuses = _with_volumes_dropped_later(
        volume_statuses,
        [*src_ep_statuses.values(), *dst_ep_statuses.values()],
    )
    return PreflightResult(
        ssh_endpoint_statuses=_with_hosts_dropped_later(
            ssh_statuses,
            observed_volume_statuses.values(),
        ),
        volume_statuses=observed_volume_statuses,
        source_endpoint_statuses=src_ep_statuses,
        destination_endpoint_statuses=dst_ep_statuses,
        sync_statuses=_sync_statuses(
            config,
            syncs,
            src_ep_statuses,
            dst_ep_statuses,
            services,
            dry_run=dry_run,
        ),
    )


def _with_volumes_dropped_later(
    volume_statuses: dict[str, VolumeStatus],
    endpoint_statuses: Sequence[SourceEndpointStatus | DestinationEndpointStatus],
) -> dict[str, VolumeStatus]:
    """
    Return *volume_statuses* with the volumes whose host dropped later on.

    A host dropping during the endpoint checks leaves the endpoint carrying its
    volume's disconnected status; recorded only there, the volume would still
    read as active in the volumes table and in troubleshoot.
    """
    dropped = {
        ep.volume_status.slug: ep.volume_status
        for ep in endpoint_statuses
        if not ep.volume_status.active and volume_statuses[ep.volume_status.slug].active
    }
    return {slug: dropped.get(slug, vs) for slug, vs in volume_statuses.items()}


def _with_hosts_dropped_later(
    ssh_statuses: dict[str, SshEndpointStatus],
    volume_statuses: Iterable[VolumeStatus],
) -> dict[str, SshEndpointStatus]:
    """
    Return *ssh_statuses* with the hosts found unreachable after their own probe.

    A host can answer its probe, then drop while one of its volumes or sync
    endpoints is observed (see :func:`_disconnected_volume_status`). The
    unreachable status is then recorded on that volume only; troubleshoot and
    the SSH table read the endpoint statuses, and skip a volume's
    ``SSH_ENDPOINT_INACTIVE`` as a pointer to them, so the drop would
    otherwise be reported nowhere.
    """
    dropped = {
        vs.ssh_endpoint_status.slug: vs.ssh_endpoint_status
        for vs in volume_statuses
        if SshEndpointErrorKind.UNREACHABLE in vs.ssh_endpoint_status.errors
    }
    return {**ssh_statuses, **dropped}


def check_step_count(
    config: Config,
    *,
    resolved_endpoints: ResolvedEndpoints,
    only_syncs: list[str] | None = None,
    exclude_locations: Collection[str] = (),
    with_services: bool = True,
) -> int:
    """
    How many progress steps :func:`check_all_syncs` reports.

    One per SSH endpoint, volume, source endpoint, destination endpoint and sync
    with an ``available-when`` or credentials (when *with_services*), so a progress bar
    can be sized before the checks start.
    """
    resolved = resolved_endpoints
    syncs = _selected_syncs(config, only_syncs)
    needed_volumes = _needed_volumes(config, syncs, only_syncs)
    volume_endpoints = {
        *volumes_by_ssh_endpoint(config, needed_volumes, resolved),
        *excluded_endpoints(config, needed_volumes, resolved),
    }
    return (
        len(volume_endpoints)
        + len(
            standalone_endpoints(
                standalone_candidates(
                    config,
                    needed_volumes,
                    only_syncs,
                    exclude_locations,
                ),
                volume_endpoints,
            ),
        )
        + len(needed_volumes)
        + len(_source_endpoints(config, syncs))
        + len(_destination_endpoints(config, syncs))
        + (len(_syncs_with_a_check(config, syncs)) if with_services else 0)
    )


def _selected_syncs(
    config: Config,
    only_syncs: list[str] | None,
) -> Mapping[str, SyncConfig]:
    return (
        {s: sc for s, sc in config.syncs.items() if s in only_syncs}
        if only_syncs is not None
        else config.syncs
    )


def _needed_volumes(
    config: Config,
    syncs: Mapping[str, SyncConfig],
    only_syncs: list[str] | None,
) -> set[str]:
    """Volumes referenced by the selected syncs (all volumes when unfiltered)."""
    return (
        {ep.volume for sc in syncs.values() for ep in config.endpoints_of(sc)}
        if only_syncs is not None
        else set(config.volumes.keys())
    )


@dataclass(frozen=True)
class _Host:
    """How the SSH endpoint phase reaches hosts (see :func:`check_all_syncs`)."""

    run: VolumeCommandRunner
    which: WhichFn
    enrich: Callable[[SshEndpoint], SshEndpoint]


def _check_ssh_endpoints(
    config: Config,
    needed_volumes: set[str],
    syncs: Mapping[str, SyncConfig],
    resolved_endpoints: ResolvedEndpoints,
    standalone_candidates: set[str],
    *,
    progress: _Progress,
    host: _Host,
) -> dict[str, SshEndpointStatus]:
    """
    Each endpoint is probed once, through a representative volume.

    Volumes are grouped by the endpoint resolution chose for them, so a volume
    reached through an alternate is probed (and reported) under that
    alternate. A location-excluded volume is never probed: its primary
    endpoint is reported as excluded unless another volume reaches it.
    The other *standalone_candidates* (bastions, alternates, orphans) are
    probed for reachability only.
    """
    by_endpoint = volumes_by_ssh_endpoint(config, needed_volumes, resolved_endpoints)
    probed = {
        ssh_slug: progress.track(
            f"ssh:{ssh_slug}",
            partial(
                _check_volume_ssh_endpoint,
                config,
                ssh_slug,
                vol_slugs,
                syncs,
                resolved_endpoints,
                host=host,
            ),
        )
        for ssh_slug, vol_slugs in by_endpoint.items()
    }
    excluded = {
        slug: progress.track(f"ssh:{slug}", partial(_excluded_ssh_status, slug))
        for slug in excluded_endpoints(config, needed_volumes, resolved_endpoints)
        if slug not in probed
    }
    volume_endpoints = {**probed, **excluded}
    standalone = {
        slug: progress.track(
            f"ssh:{slug}",
            partial(_check_standalone_endpoint, config, slug, host),
        )
        for slug in standalone_endpoints(
            standalone_candidates,
            volume_endpoints.keys(),
        )
    }
    return {**volume_endpoints, **standalone}


def _excluded_ssh_status(slug: str) -> SshEndpointStatus:
    return SshEndpointStatus.from_diagnostics(
        slug=slug,
        diagnostics=SshEndpointDiagnostics(location_excluded=True),
    )


def _volume_ssh_status(
    volume: Volume,
    ssh_statuses: dict[str, SshEndpointStatus],
    resolved_endpoints: ResolvedEndpoints,
) -> SshEndpointStatus:
    """
    Return the status of the endpoint *volume* is reached through.

    An excluded volume gets its own excluded status, under its first candidate,
    even when another volume reached that endpoint, since nothing may reach
    this one.
    """
    match volume:
        case RemoteVolume() if location_excluded(volume, resolved_endpoints):
            return _excluded_ssh_status(volume.endpoint_candidates[0])
        case _:
            return ssh_statuses[ssh_endpoint_slug(volume, resolved_endpoints)]


def _check_volume_ssh_endpoint(
    config: Config,
    ssh_slug: str,
    vol_slugs: list[str],
    syncs: Mapping[str, SyncConfig],
    resolved_endpoints: ResolvedEndpoints,
    *,
    host: _Host,
) -> SshEndpointStatus:
    diag = observe_ssh_endpoint(
        config.volumes[vol_slugs[0]],
        resolved_endpoints=resolved_endpoints,
        mount_engines=_mount_engines_on(config, vol_slugs),
        programs=_programs_on(config, vol_slugs, syncs),
        versioned_programs=_versioned_programs_on(config, vol_slugs, syncs),
        run=host.run,
        which=host.which,
    )
    return SshEndpointStatus.from_diagnostics(
        slug=ssh_slug,
        diagnostics=diag,
        needs=_compute_tool_needs(config, vol_slugs, syncs),
    )


def _check_standalone_endpoint(
    config: Config,
    slug: str,
    host: _Host,
) -> SshEndpointStatus:
    """Reachability-only probe for an endpoint no needed volume uses."""
    server = host.enrich(config.ssh_endpoints[slug])
    proxy_chain = [host.enrich(hop) for hop in resolve_proxy_chain(config, server)]
    return SshEndpointStatus.from_diagnostics(
        slug=slug,
        diagnostics=observe_standalone_endpoint(server, proxy_chain, run=host.run),
    )


def _endpoints_on(
    config: Config,
    vol_slugs: list[str],
    syncs: Mapping[str, SyncConfig],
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
    vol_slugs: list[str],
    syncs: Mapping[str, SyncConfig],
) -> list[SyncConfig]:
    """Return the enabled syncs with an endpoint on *vol_slugs*."""
    return [
        sync
        for sync in syncs.values()
        if sync.enabled
        and any(ep.volume in vol_slugs for ep in config.endpoints_of(sync))
    ]


def _programs_on(
    config: Config,
    vol_slugs: list[str],
    syncs: Mapping[str, SyncConfig],
) -> tuple[str, ...]:
    """Return the programs that syncs need on the host of *vol_slugs*."""
    return tuple(
        dict.fromkeys(
            program
            for sync in _syncs_on(config, vol_slugs, syncs)
            for program in required_programs(sync, config)
        ),
    )


def _versioned_programs_on(
    config: Config,
    vol_slugs: list[str],
    syncs: Mapping[str, SyncConfig],
) -> tuple[str, ...]:
    """Return those of the programs above whose version matters to some sync."""
    return tuple(
        dict.fromkeys(
            program
            for sync in _syncs_on(config, vol_slugs, syncs)
            for program in minimum_versions(sync)
        ),
    )


def _mount_engines_on(
    config: Config,
    vol_slugs: list[str],
) -> frozenset[MountEngineName]:
    """Return the mount engines of *vol_slugs*, which are on one host."""
    return frozenset(
        mount.engine
        for slug in vol_slugs
        if (mount := config.volumes[slug].mount) is not None
    )


def _compute_tool_needs(
    config: Config,
    vol_slugs: list[str],
    syncs: Mapping[str, SyncConfig],
) -> SshEndpointToolNeeds:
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
        mount_engines=_mount_engines_on(config, vol_slugs),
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


def _check_volumes(
    config: Config,
    needed_volumes: set[str],
    ssh_statuses: dict[str, SshEndpointStatus],
    resolved_endpoints: ResolvedEndpoints,
    mount_observations: dict[str, MountObservation],
    *,
    progress: _Progress,
    platform: str,
    run: VolumeCommandRunner,
) -> dict[str, VolumeStatus]:
    """Observe and interpret every needed volume (sorted for stable output)."""
    return {
        slug: progress.track(
            f"vol:{slug}",
            partial(
                _check_volume,
                config.volumes[slug],
                _volume_ssh_status(
                    config.volumes[slug],
                    ssh_statuses,
                    resolved_endpoints,
                ),
                resolved_endpoints,
                mount_observations.get(slug),
                platform=platform,
                run=run,
            ),
        )
        for slug in sorted(needed_volumes)
    }


def _check_volume(
    vol: Volume,
    ssh_status: SshEndpointStatus,
    resolved_endpoints: ResolvedEndpoints,
    mount_observation: MountObservation | None,
    *,
    platform: str,
    run: VolumeCommandRunner,
) -> VolumeStatus:
    """Observe one volume unless its (remote) SSH endpoint is unusable."""
    host_tools = ssh_status.diagnostics.host_tools
    observable = ssh_status.usable or isinstance(vol, LocalVolume)
    try:
        diagnostics = (
            observe_volume(
                vol,
                host_tools=host_tools,
                mount_tools=ssh_status.diagnostics.mount_tools,
                resolved_endpoints=resolved_endpoints,
                mount_observation=mount_observation,
                platform=platform,
                run=run,
            )
            if observable and host_tools is not None
            else None
        )
    except ssh_connection_errors() as e:
        return _disconnected_volume_status(vol, ssh_status, e)
    return VolumeStatus.from_diagnostics(
        slug=vol.slug,
        config=vol,
        ssh_endpoint_status=ssh_status,
        diagnostics=diagnostics,
    )


def _disconnected_volume_status(
    vol: Volume,
    ssh_status: SshEndpointStatus,
    error: BaseException,
) -> VolumeStatus:
    """
    Return the status of a remote volume whose host dropped after the first probes.

    Remote commands reuse a pooled connection, but a host can still go away
    (a NAS falling asleep, Wi-Fi dropping) half-way through preflight.  That
    host is then unreachable for this volume — inactive, with the cause
    recorded — rather than a traceback that stops every other sync too.
    For a local volume the error is not a connection failure: it propagates.
    """
    match vol:
        case RemoteVolume():
            return VolumeStatus.from_diagnostics(
                slug=vol.slug,
                config=vol,
                ssh_endpoint_status=SshEndpointStatus.from_diagnostics(
                    slug=ssh_status.slug,
                    diagnostics=unreachable_diagnostics(error),
                ),
                diagnostics=None,
            )
        case LocalVolume():
            raise error


def _source_endpoints(
    config: Config,
    syncs: Mapping[str, SyncConfig],
) -> dict[str, SyncEndpoint]:
    """Return the source endpoints of *syncs* by slug, each once."""
    endpoints = [config.source_endpoint(s) for s in syncs.values()]
    return {ep.slug: ep for ep in endpoints if ep is not None}


def _destination_endpoints(
    config: Config,
    syncs: Mapping[str, SyncConfig],
) -> dict[str, SyncEndpoint]:
    """Return the destination endpoints of *syncs* by slug, each once."""
    endpoints = [config.destination_endpoint(s) for s in syncs.values()]
    return {ep.slug: ep for ep in endpoints if ep is not None}


def _check_sync_endpoints(
    config: Config,
    syncs: Mapping[str, SyncConfig],
    volume_statuses: dict[str, VolumeStatus],
    resolved_endpoints: ResolvedEndpoints,
    progress: _Progress,
    *,
    run: VolumeCommandRunner,
) -> tuple[dict[str, SourceEndpointStatus], dict[str, DestinationEndpointStatus]]:
    src = {
        slug: progress.track(
            f"src:{slug}",
            partial(
                _check_source_endpoint,
                ep,
                volume_statuses[ep.volume],
                _endpoint_probe(config, ep, volume_statuses),
                resolved_endpoints,
                run=run,
            ),
        )
        for slug, ep in _source_endpoints(config, syncs).items()
    }
    writers = {
        sync.destination: sync
        for sync in syncs.values()
        if isinstance(sync, RsyncSyncConfig)
    }
    dst = {
        slug: progress.track(
            f"dst:{slug}",
            partial(
                _check_destination_endpoint,
                ep,
                volume_statuses[ep.volume],
                _endpoint_probe(config, ep, volume_statuses),
                resolved_endpoints,
                writer=writers.get(slug),
                run=run,
            ),
        )
        for slug, ep in _destination_endpoints(config, syncs).items()
    }
    return src, dst


def _check_source_endpoint(
    ep: SyncEndpoint,
    volume_status: VolumeStatus,
    probe: _EndpointProbe | None,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner,
) -> SourceEndpointStatus:
    diagnostics, observed_volume_status = _observe_endpoint(
        volume_status,
        lambda p: observe_source_endpoint(ep, p.volume, resolved_endpoints, run=run),
        probe,
    )
    return SourceEndpointStatus.from_diagnostics(
        endpoint=ep,
        volume_status=observed_volume_status,
        diagnostics=diagnostics,
    )


def _check_destination_endpoint(
    ep: SyncEndpoint,
    volume_status: VolumeStatus,
    probe: _EndpointProbe | None,
    resolved_endpoints: ResolvedEndpoints,
    *,
    writer: RsyncSyncConfig | None,
    run: VolumeCommandRunner,
) -> DestinationEndpointStatus:
    diagnostics, observed_volume_status = _observe_endpoint(
        volume_status,
        lambda p: observe_destination_endpoint(
            ep,
            p.volume,
            p.capabilities,
            resolved_endpoints,
            host_tools=p.host_tools,
            compares_permissions=writer is not None and compares_permissions(writer),
            may_ignore_permissions=(
                writer is not None and may_ignore_permissions(writer)
            ),
            run=run,
        ),
        probe,
    )
    return DestinationEndpointStatus.from_diagnostics(
        endpoint=ep,
        volume_status=observed_volume_status,
        diagnostics=diagnostics,
    )


def _observe_endpoint[D](
    volume_status: VolumeStatus,
    observe: Callable[[_EndpointProbe], D],
    probe: _EndpointProbe | None,
) -> tuple[D | None, VolumeStatus]:
    """
    Observe a sync endpoint, and return its diagnostics and its volume's status.

    No diagnostics when there is nothing to probe (*probe* is ``None``), or when
    the host drops during the observation: the volume's status is then the
    disconnected one (see :func:`_disconnected_volume_status`).
    """
    try:
        return (observe(probe) if probe is not None else None, volume_status)
    except ssh_connection_errors() as e:
        return (
            None,
            _disconnected_volume_status(
                volume_status.config,
                volume_status.ssh_endpoint_status,
                e,
            ),
        )


@dataclass(frozen=True)
class _EndpointProbe:
    """What observing a sync endpoint needs from the lower layers."""

    volume: Volume
    capabilities: VolumeCapabilities
    host_tools: HostToolCapabilities


def _endpoint_probe(
    config: Config,
    ep: SyncEndpoint,
    volume_statuses: dict[str, VolumeStatus],
) -> _EndpointProbe | None:
    """Probe inputs for *ep*, or ``None`` when its volume is not active."""
    vol_status = volume_statuses[ep.volume]
    vol = config.volumes[ep.volume]
    host_tools = vol_status.ssh_endpoint_status.diagnostics.host_tools
    caps = (
        vol_status.diagnostics.capabilities
        if vol_status.diagnostics is not None
        else None
    )
    return (
        _EndpointProbe(volume=vol, capabilities=caps, host_tools=host_tools)
        if vol_status.active and caps is not None and host_tools is not None
        else None
    )


def _syncs_with_a_check(
    config: Config,
    syncs: Mapping[str, SyncConfig],
) -> dict[str, SyncConfig]:
    """Return the enabled syncs with a service or credentials to check."""
    # The prompt provider asks when the command is about to run, not in a check.
    checks_credentials = is_prefetchable(config.credential_provider)
    return {
        slug: sync
        for slug, sync in syncs.items()
        if sync.enabled
        and (
            has_service_check(sync)
            or (config.credential_ids_of(sync) and checks_credentials)
        )
    }


def _check_services(
    config: Config,
    syncs: Mapping[str, SyncConfig],
    src_ep_statuses: dict[str, SourceEndpointStatus],
    dst_ep_statuses: dict[str, DestinationEndpointStatus],
    resolved_endpoints: ResolvedEndpoints,
    *,
    progress: _Progress,
    credential_fn: CredentialFn | None,
    run: VolumeCommandRunner,
) -> dict[str, ServiceDiagnostics]:
    """Return what checking the outside needs of each of *syncs* found."""
    return {
        slug: progress.track(
            f"sync:{slug}",
            partial(
                _check_service,
                config,
                sync,
                [
                    *(src_ep_statuses[s] for s in [sync.source] if s is not None),
                    *(dst_ep_statuses[s] for s in [sync.destination] if s is not None),
                ],
                resolved_endpoints,
                credential_fn=credential_fn,
                run=run,
            ),
        )
        for slug, sync in syncs.items()
    }


def _check_service(
    config: Config,
    sync: SyncConfig,
    endpoints: Sequence[SourceEndpointStatus | DestinationEndpointStatus],
    resolved_endpoints: ResolvedEndpoints,
    *,
    credential_fn: CredentialFn | None,
    run: VolumeCommandRunner,
) -> ServiceDiagnostics:
    """
    Check what *sync* needs outside the volumes.

    Its credentials are retrieved even when its drive is absent, so that the approval a
    credential store may ask for is not left to the day the drive is there. One that is
    missing is then no problem yet, as a LUKS passphrase is not.
    """
    retrieve = credential_fn if is_prefetchable(config.credential_provider) else None
    missing = (
        _missing_credentials(config.credential_ids_of(sync), retrieve)
        if retrieve is not None
        else ()
    )
    runnable = (
        all(ep.active for ep in endpoints)
        and not missing_programs(required_programs(sync, config), endpoints)
        and not outdated_programs(minimum_versions(sync), endpoints)
    )
    return (
        ServiceDiagnostics(
            answer=check_service(
                sync,
                config,
                resolved_endpoints,
                credential_fn=retrieve if not missing else None,
                run=run,
            ),
            missing_credentials=missing,
        )
        if runnable
        else ServiceDiagnostics()
    )


def _missing_credentials(
    credential_ids: Sequence[str],
    credential_fn: CredentialFn,
) -> tuple[str, ...]:
    """Return those of *credential_ids* that cannot be retrieved."""
    return tuple(
        credential_id
        for credential_id in credential_ids
        if not _is_retrievable(credential_id, credential_fn)
    )


def _is_retrievable(credential_id: str, credential_fn: CredentialFn) -> bool:
    try:
        credential_fn(credential_id)
    except CredentialError:
        return False
    else:
        return True


def _sync_statuses(
    config: Config,
    syncs: Mapping[str, SyncConfig],
    src_ep_statuses: dict[str, SourceEndpointStatus],
    dst_ep_statuses: dict[str, DestinationEndpointStatus],
    services: Mapping[str, ServiceDiagnostics],
    *,
    dry_run: bool,
) -> dict[str, SyncStatus]:
    """Sync-level interpretation — pure computation, no I/O."""
    return {
        slug: SyncStatus.from_diagnostics(
            sync=_as_run(sync, dst_ep_statuses),
            src_endpoint=config.source_endpoint(sync),
            src_ep_status=(
                src_ep_statuses[sync.source] if sync.source is not None else None
            ),
            dst_ep_status=(
                dst_ep_statuses[sync.destination]
                if sync.destination is not None
                else None
            ),
            selected_syncs=syncs,
            programs=required_programs(sync, config),
            minimum_versions=minimum_versions(sync),
            dry_run=dry_run,
            service=services.get(slug),
        )
        for slug, sync in syncs.items()
    }


def _as_run(
    sync: SyncConfig,
    dst_ep_statuses: Mapping[str, DestinationEndpointStatus],
) -> SyncConfig:
    """Return *sync* as a run takes it: without permissions where they are ignored."""
    if not isinstance(sync, RsyncSyncConfig):
        return sync
    diagnostics = dst_ep_statuses[sync.destination].diagnostics
    ignored = diagnostics is not None and diagnostics.permissions_ignored
    return without_permissions(sync) if ignored else sync
