"""Reading the drives of a host, and saying why one could not be read."""

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum, auto

from nbkp.config import (
    LOCAL_HOST_SLUG,
    Config,
    SshEndpointSlug,
    UdisksMountConfig,
    Volume,
    VolumeSlug,
)
from nbkp.disks.selection import lifecycle_volumes
from nbkp.mountengine.errors import DeviceProbeError
from nbkp.mountengine.results import missing_local_tool
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.remote.errors import describe_error, ssh_connection_errors


class ProbeProblemKind(StrEnum):
    """Why a drive could not be read."""

    UNREACHABLE = auto()
    TOOL_NOT_INSTALLED = auto()
    PROBE_FAILED = auto()


@dataclass(frozen=True)
class ProbeProblem:
    """Why a drive could not be read, with the error or the name of the tool."""

    kind: ProbeProblemKind
    detail: str


def probe_drive[T](volume: Volume, probe: Callable[[], T]) -> T | ProbeProblem:
    """Return what *probe* reads of *volume*, or why it could not."""
    try:
        return probe()
    except DeviceProbeError as e:
        return ProbeProblem(ProbeProblemKind.PROBE_FAILED, str(e))
    except ssh_connection_errors() as e:
        tool = missing_local_tool(volume, e)
        return (
            ProbeProblem(ProbeProblemKind.TOOL_NOT_INSTALLED, tool)
            if tool is not None
            else ProbeProblem(ProbeProblemKind.UNREACHABLE, describe_error(e))
        )


def linux_drives(
    config: Config,
    resolved: ResolvedEndpoints,
    names: list[VolumeSlug] | None = None,
) -> list[tuple[Volume, UdisksMountConfig]]:
    """Return the volumes that are a drive of a Linux host, not a disk image."""
    return [
        (volume, mount)
        for volume, mount in linux_volumes(config, resolved, names)
        if mount.image is None
    ]


def linux_volumes(
    config: Config,
    resolved: ResolvedEndpoints,
    names: list[VolumeSlug] | None = None,
) -> list[tuple[Volume, UdisksMountConfig]]:
    """Return the volumes that are a drive or a disk image of a Linux host."""
    return [
        (volume, mount)
        for _slug, volume, mount in lifecycle_volumes(config, resolved, names)
        if isinstance(mount, UdisksMountConfig)
    ]


def host_of(volume: Volume, resolved: ResolvedEndpoints) -> SshEndpointSlug:
    """Return the SSH endpoint *volume* is reached by, or ``localhost``."""
    endpoint = resolved.get(volume.slug)
    return endpoint.server.slug if endpoint is not None else LOCAL_HOST_SLUG


def user_on(volume: Volume, resolved: ResolvedEndpoints) -> str | None:
    """Return who nbkp is on the host of *volume*, ``None`` for this host."""
    endpoint = resolved.get(volume.slug)
    return endpoint.server.user if endpoint is not None else None


def volume_on(
    host: SshEndpointSlug,
    config: Config,
    resolved: ResolvedEndpoints,
) -> Volume:
    """Return a volume on *host*, to run commands there with."""
    return next(
        volume
        for _, volume, _ in lifecycle_volumes(config, resolved)
        if host_of(volume, resolved) == host
    )


def by_host[T](
    items: list[tuple[Volume, T]],
    resolved: ResolvedEndpoints,
) -> dict[SshEndpointSlug, list[T]]:
    """Return the second of each pair of *items*, by the host of its volume."""
    hosts = dict[SshEndpointSlug, list[T]]()
    for volume, item in items:
        hosts.setdefault(host_of(volume, resolved), []).append(item)
    return hosts
