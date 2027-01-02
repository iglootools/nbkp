"""
The commands that fix several issues at once, for ``troubleshoot`` to start with.

An issue has its own fix all the same: a command can be the wrong one for a host, and
its script takes root there.
"""

from collections.abc import Iterable, Iterator
from dataclasses import dataclass

from nbkp.config import LOCAL_HOST_SLUG, SshEndpointSlug, SyncSlug, VolumeSlug
from nbkp.identity.places import PlaceStatus
from nbkp.preflight.issues import TroubleshootIssue
from nbkp.preflight.output.remediation import TroubleshootContext
from nbkp.preflight.packages import has_package
from nbkp.preflight.severity import PreflightErrorKind, PreflightWarningKind
from nbkp.preflight.status.endpoint import (
    DestinationEndpointErrorKind,
    SourceEndpointErrorKind,
)
from nbkp.preflight.status.ssh import SshEndpointErrorKind, SshEndpointWarningKind
from nbkp.preflight.status.sync import SyncErrorKind
from nbkp.preflight.status.volume import VolumeErrorKind


@dataclass(frozen=True)
class Shortcut:
    """A command that fixes several issues, and what it does."""

    purpose: str
    command: str


# What the script of `hosts setup-script` installs or configures. Not what every Linux
# has, such as lsblk, nor ZFS, which each distribution installs in its own way.
_HOST_SETUP: frozenset[PreflightErrorKind | PreflightWarningKind] = frozenset(
    {
        SshEndpointErrorKind.RSYNC_NOT_FOUND,
        SshEndpointErrorKind.BTRFS_NOT_FOUND,
        SshEndpointErrorKind.UDISKSCTL_NOT_FOUND,
        SshEndpointErrorKind.UDISKSD_NOT_RUNNING,
        SshEndpointErrorKind.TCRYPT_NOT_ENABLED,
        SshEndpointErrorKind.UDISKS_LVM_MODULE_MISSING,
        SshEndpointErrorKind.PYTHON_NOT_FOUND,
        SshEndpointErrorKind.FSCRYPT_NOT_FOUND,
        SshEndpointErrorKind.GOCRYPTFS_NOT_FOUND,
        SshEndpointErrorKind.FUSERMOUNT_NOT_FOUND,
        SshEndpointWarningKind.UDISKS_BTRFS_MODULE_MISSING,
        VolumeErrorKind.POLKIT_RULES_MISSING,
    },
)

# What `init` creates. Not `latest`, as it depends on which snapshots are there.
_VOLUME_SETUP: frozenset[PreflightErrorKind | PreflightWarningKind] = frozenset(
    {
        VolumeErrorKind.SENTINEL_NOT_FOUND,
        SourceEndpointErrorKind.SENTINEL_NOT_FOUND,
        SourceEndpointErrorKind.SNAPSHOTS_DIR_NOT_FOUND,
        SourceEndpointErrorKind.IN_PLACE_SNAPSHOTS_NOT_SET_UP,
        DestinationEndpointErrorKind.SENTINEL_NOT_FOUND,
        DestinationEndpointErrorKind.IN_PLACE_SNAPSHOTS_NOT_SET_UP,
        DestinationEndpointErrorKind.SNAPSHOTS_DIR_NOT_FOUND,
        DestinationEndpointErrorKind.STAGING_NOT_FOUND,
    },
)


_ID_CONFLICTS: frozenset[PreflightErrorKind | PreflightWarningKind] = frozenset(
    {
        VolumeErrorKind.ID_CONFLICT,
        SourceEndpointErrorKind.ID_CONFLICT,
        DestinationEndpointErrorKind.ID_CONFLICT,
    },
)


def shortcuts_for(
    issues: list[TroubleshootIssue],
    ctx: TroubleshootContext,
) -> list[Shortcut]:
    """Return the commands to start with, in the order to run them."""
    hosts = _unique(host for issue in issues for host in _hosts_to_set_up(issue, ctx))
    volumes = _unique(v for issue in issues for v in _volumes_to_prepare(issue, ctx))
    syncs = _unique(
        SyncSlug(issue.sync.slug)
        for issue in issues
        if issue.sync is not None
        and issue.error is SyncErrorKind.SERVICE_ID_CONFLICT
        # A folder that has another id has to be looked at first.
        and _is_folder_without_id(SyncSlug(issue.sync.slug), ctx)
    )
    return [
        *(
            Shortcut(
                f"Set up {host}, with a script for you to run there as root",
                ctx.invocation.command(
                    *("hosts", "setup-script", "--host", host, "--copy"),
                    endpoint_flags=False,
                ),
            )
            for host in hosts
            # The script is for Linux.
            if host != LOCAL_HOST_SLUG or ctx.local_is_linux
        ),
        *(
            [
                Shortcut(
                    f"Prepare {', '.join(volumes)} and the folders there, if they are"
                    " the right ones, with the drives attached",
                    ctx.invocation.command(
                        "init",
                        *(arg for slug in volumes for arg in ("--volume", slug)),
                    ),
                ),
            ]
            if volumes
            else []
        ),
        *(
            [
                Shortcut(
                    f"See what is in the folders of {', '.join(syncs)}, to give them"
                    " an id with the same command without --dry-run",
                    ctx.invocation.command(
                        "init",
                        *(arg for slug in syncs for arg in ("--sync", slug)),
                        "--dry-run",
                    ),
                ),
            ]
            if syncs
            else []
        ),
    ]


def _is_folder_without_id(slug: SyncSlug, ctx: TroubleshootContext) -> bool:
    """Return whether the cloud folder of the sync *slug* never had an id."""
    conflict = ctx.identity.service_conflict(slug) if ctx.identity is not None else None
    return conflict is not None and conflict.found.status is PlaceStatus.WITHOUT_ID


def _hosts_to_set_up(
    issue: TroubleshootIssue,
    ctx: TroubleshootContext,
) -> Iterator[SshEndpointSlug]:
    if issue.error in _HOST_SETUP:
        if issue.ssh_status is not None:
            yield issue.ssh_status.slug
        if issue.vol_status is not None:
            yield issue.vol_status.ssh_endpoint_status.slug
    # A sync says which programs it lacks, but not on which of its hosts.
    if (
        issue.error is SyncErrorKind.ENGINE_TOOL_UNAVAILABLE
        and issue.sync is not None
        and any(map(has_package, issue.missing_programs))
    ):
        for endpoint in ctx.config.endpoints_of(issue.sync):
            resolved = ctx.resolved_endpoints.get(endpoint.volume)
            yield resolved.server.slug if resolved is not None else LOCAL_HOST_SLUG


def _volumes_to_prepare(
    issue: TroubleshootIssue,
    ctx: TroubleshootContext,
) -> Iterator[VolumeSlug]:
    if issue.error not in _VOLUME_SETUP and not _has_no_id(issue, ctx):
        return
    if issue.vol_status is not None:
        yield issue.vol_status.slug
    if issue.sync is None:
        return
    endpoint = (
        ctx.config.source_endpoint(issue.sync)
        if isinstance(issue.error, SourceEndpointErrorKind)
        else ctx.config.destination_endpoint(issue.sync)
    )
    # Only root can create the dataset that ZFS snapshots are of.
    if endpoint is not None and not (
        issue.error is DestinationEndpointErrorKind.STAGING_NOT_FOUND
        and endpoint.snapshot_mode == "zfs"
    ):
        yield endpoint.volume


def _has_no_id(issue: TroubleshootIssue, ctx: TroubleshootContext) -> bool:
    """Return whether the place of *issue* never had an id, as its sentinel is older."""
    if ctx.identity is None or issue.error not in _ID_CONFLICTS:
        return False
    conflict = next(
        (c for c in ctx.identity.update.places if c.look.name == issue.subject),
        None,
    )
    return conflict is not None and conflict.look.found.status is PlaceStatus.WITHOUT_ID


def _unique[S: str](slugs: Iterable[S]) -> list[S]:
    return list(dict.fromkeys(slugs))
