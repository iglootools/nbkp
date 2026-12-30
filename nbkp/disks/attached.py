"""The disks that are plugged into the hosts of the config, whatever they hold."""

from collections.abc import Collection
from dataclasses import dataclass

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
from nbkp.disks.probing import ProbeProblem, probe_drive
from nbkp.mountengine.attached import AttachedDisk
from nbkp.mountengine.comparison import BlockDevice
from nbkp.mountengine.udisks.drive import holds_volume, list_disks
from nbkp.remote.dispatch import VolumeCommandRunner, run_on_volume
from nbkp.remote.endpoints import ResolvedEndpoints, location_excluded


@dataclass(frozen=True)
class HostDisks:
    """What is plugged into one host."""

    names: tuple[SshEndpointSlug, ...]
    """The SSH endpoints that lead to it, or ``localhost``."""
    disks: tuple[AttachedDisk, ...] = ()
    problem: ProbeProblem | None = None
    """Why they could not be read."""


def hosts_to_list(config: Config, *, local_is_linux: bool) -> list[SshEndpointSlug]:
    """Return the names of the hosts whose disks nbkp can list."""
    return [*([LOCAL_HOST_SLUG] if local_is_linux else []), *config.ssh_endpoints]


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
    resolved: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner = run_on_volume,
) -> list[HostDisks]:
    """
    List the disks of *hosts*, which :func:`with_hosts_as_volumes` returned.

    Two endpoints that lead to the same disks are one host.
    """
    read = [
        _read(volume, resolved, run)
        for volume in hosts.volumes.values()
        if not location_excluded(volume, resolved)
    ]
    merged = dict[object, HostDisks]()
    for host in read:
        # A lasting name has the serial number of the disk in it.
        links = tuple(link for disk in host.disks for link in disk.links)
        key = links or host.names
        names = merged[key].names if key in merged else ()
        merged[key] = HostDisks((*names, *host.names), host.disks, host.problem)
    return list(merged.values())


def _read(
    volume: Volume,
    resolved: ResolvedEndpoints,
    run: VolumeCommandRunner,
) -> HostDisks:
    host = volume.ssh_endpoint if isinstance(volume, RemoteVolume) else LOCAL_HOST_SLUG
    found = probe_drive(volume, lambda: list_disks(volume, resolved, run=run))
    return (
        HostDisks((host,), problem=found)
        if isinstance(found, ProbeProblem)
        else HostDisks((host,), tuple(found))
    )


def volumes_with(device: BlockDevice, config: Config) -> list[VolumeSlug]:
    """Return the volumes of *config* that are found by the UUID of *device*."""
    return [
        slug
        for slug, volume in config.volumes.items()
        if isinstance(volume.mount, UdisksMountConfig)
        and holds_volume(device, volume.mount)
    ]
