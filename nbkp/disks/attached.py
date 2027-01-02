"""The disks that are plugged into the hosts of the config, whatever they hold."""

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, replace

from nbkp.config import (
    LOCAL_HOST_SLUG,
    Config,
    LocalVolume,
    RemoteVolume,
    SshEndpointSlug,
    UdisksMountConfig,
    Volume,
    VolumeSlug,
)
from nbkp.disks.probing import ProbeProblem, host_of, probe_drive
from nbkp.disks.status import VolumeStatus, VolumeStatusKind
from nbkp.mountengine.attached import AttachedDisk
from nbkp.mountengine.comparison import BlockDevice
from nbkp.mountengine.engines import (
    DriveEngineName,
    holds_volume,
    list_disks,
    local_drive_engine,
    volumes_on,
)
from nbkp.remote.dispatch import VolumeCommandRunner, run_on_volume
from nbkp.remote.endpoints import ResolvedEndpoints, location_excluded


@dataclass(frozen=True)
class HostDisks:
    """What is plugged into one host."""

    names: tuple[SshEndpointSlug, ...]
    """The SSH endpoints that lead to it, or ``localhost``."""
    engine: DriveEngineName
    """The one for its drives."""
    disks: tuple[AttachedDisk, ...] = ()
    problem: ProbeProblem | None = None
    """Why they could not be read."""


def hosts_to_list(
    config: Config,
    *,
    platform: str,
) -> dict[SshEndpointSlug, DriveEngineName]:
    """
    Return the engine for the drives of each host whose disks nbkp can list.

    *platform* is that of the machine nbkp runs on.
    """
    local = local_drive_engine(platform)
    # The config has no other engine for a volume on another host.
    remote: DriveEngineName = "udisks"
    return {
        **({LOCAL_HOST_SLUG: local} if local is not None else {}),
        **dict.fromkeys(config.ssh_endpoints, remote),
    }


def volumes_on_hosts(
    config: Config,
    hosts: Collection[SshEndpointSlug],
) -> list[VolumeSlug]:
    """Return the volumes that one of *hosts* leads to."""
    return [
        slug
        for slug, volume in config.volumes.items()
        if not _candidates(volume).isdisjoint(hosts)
    ]


def _candidates(volume: Volume) -> set[SshEndpointSlug]:
    return (
        {volume.ssh_endpoint, *(volume.ssh_endpoints or ())}
        if isinstance(volume, RemoteVolume)
        else {LOCAL_HOST_SLUG}
    )


def hosts_still_to_read(
    engines: Mapping[SshEndpointSlug, DriveEngineName],
    config: Config,
    resolved: ResolvedEndpoints,
    statuses: Sequence[VolumeStatus],
) -> dict[SshEndpointSlug, DriveEngineName]:
    """
    Return those of *engines* to read the disks of, once the volumes were probed.

    Without a host that was just found away, which would time out again, nor the other
    endpoints of one that a volume was reached by.
    """
    away = {
        host_of(config.volumes[status.volume_slug], resolved)
        for status in statuses
        if status.kind is VolumeStatusKind.UNREACHABLE
    }
    others = {
        name
        for volume in config.volumes.values()
        if volume.slug in resolved and host_of(volume, resolved) in engines
        for name in _candidates(volume) - {host_of(volume, resolved)}
    }
    return {
        host: engine
        for host, engine in engines.items()
        if host not in away and host not in others
    }


def with_hosts_as_volumes(config: Config, hosts: Collection[SshEndpointSlug]) -> Config:
    """
    Return *config* with a volume for each of *hosts*, named after it, and no other.

    Commands run on the host of a volume, and a host can have none yet.
    """
    volumes: list[Volume] = [
        LocalVolume(slug=host, path="/")
        if host == LOCAL_HOST_SLUG
        else RemoteVolume(slug=host, ssh_endpoint=host, path="/")
        for host in hosts
    ]
    return Config(
        ssh_endpoints=config.ssh_endpoints,
        volumes={volume.slug: volume for volume in volumes},
    )


def attached_disks(
    hosts: Config,
    engines: Mapping[SshEndpointSlug, DriveEngineName],
    resolved: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner = run_on_volume,
) -> list[HostDisks]:
    """
    List the disks of *hosts*, which :func:`with_hosts_as_volumes` returned.

    *engines* are those that :func:`hosts_to_list` has for them.

    Two endpoints that lead to the same disks are one host.
    """
    read = [
        _read(volume, engines, resolved, run)
        for volume in hosts.volumes.values()
        if not location_excluded(volume, resolved)
    ]
    merged = dict[object, HostDisks]()
    for host in read:
        # A lasting name has the serial number of the disk in it.
        links = tuple(link for disk in host.disks for link in disk.links)
        key = links or host.names
        names = merged[key].names if key in merged else ()
        merged[key] = replace(host, names=(*names, *host.names))
    return list(merged.values())


def _read(
    volume: Volume,
    engines: Mapping[SshEndpointSlug, DriveEngineName],
    resolved: ResolvedEndpoints,
    run: VolumeCommandRunner,
) -> HostDisks:
    host = volume.ssh_endpoint if isinstance(volume, RemoteVolume) else LOCAL_HOST_SLUG
    found = probe_drive(
        volume,
        lambda: list_disks(engines[host], volume, resolved, run=run),
    )
    return (
        HostDisks((host,), engines[host], problem=found)
        if isinstance(found, ProbeProblem)
        else HostDisks((host,), engines[host], tuple(found))
    )


def disks_of_host(
    volume: Volume,
    resolved: ResolvedEndpoints,
    *,
    platform: str | None,
    run: VolumeCommandRunner = run_on_volume,
) -> tuple[AttachedDisk, ...]:
    """
    Return the disks of the host of *volume*, none when they cannot be read.

    *platform* is that of the machine nbkp runs on.
    """
    engine = (
        "udisks"
        if isinstance(volume, RemoteVolume)
        else local_drive_engine(platform)
        if platform is not None
        else None
    )
    if engine is None:
        return ()
    found = probe_drive(
        volume,
        lambda: list_disks(engine, volume, resolved, run=run),
    )
    return () if isinstance(found, ProbeProblem) else tuple(found)


def volumes_with(device: BlockDevice, config: Config) -> list[VolumeSlug]:
    """Return the volumes of *config* that are found by the UUID of *device*."""
    return [
        slug
        for slug, volume in config.volumes.items()
        if volume.mount is not None and holds_volume(device, volume.mount)
    ]


def volumes_using(disk: AttachedDisk, config: Config) -> tuple[VolumeSlug, ...]:
    """Return the volumes of *config* whose drive is *disk*, by UUID or by name."""
    by_uuid = [slug for d in disk.devices for slug in volumes_with(d[-1], config)]
    by_name = [
        slug
        for slug, volume in config.volumes.items()
        if isinstance(volume.mount, UdisksMountConfig)
        and volume.mount.drive is not None
        and volume.mount.drive.disk in disk.links
    ]
    return tuple(dict.fromkeys([*by_uuid, *by_name]))


def unused_disks(host: HostDisks, config: Config) -> tuple[AttachedDisk, ...]:
    """Return the disks of *host* that *config* leaves out, or a volume of."""
    return tuple(
        disk
        for disk in host.disks
        if not volumes_using(disk, config)
        or any(
            not volumes_with(device, config)
            for device in volumes_on(host.engine, disk)
            if not disk.holds_system
        )
    )
