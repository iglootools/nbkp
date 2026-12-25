"""Layer 1 — SSH endpoint: reachability and host tool availability."""

import enum
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict, computed_field

from nbkp.disks import MountToolCapabilities


class SshEndpointErrorKind(enum.StrEnum):
    """
    Errors of an SSH endpoint, host tool availability included.

    Host tool availability errors live here because tool presence is a property of the
    host, shared by all volumes on that host.
    """

    UNREACHABLE = "unreachable"
    LOCATION_EXCLUDED = "location-excluded"
    AUTH_FAILED = "auth-failed"

    # Needed by the syncs that run rsync, and only those (see ENGINE_TOOL_ERRORS)
    RSYNC_NOT_FOUND = "rsync-not-found"
    RSYNC_TOO_OLD = "rsync-too-old"

    # Needed when any endpoint on this host has btrfs snapshots
    BTRFS_NOT_FOUND = "btrfs-not-found"

    # Needed when any endpoint on this host has ZFS snapshots
    ZFS_NOT_FOUND = "zfs-not-found"

    # Needed when any endpoint on this host has snapshots
    STAT_NOT_FOUND = "stat-not-found"

    # Needed when any endpoint on this host has btrfs snapshots,
    # or any mount-managed volume needs mountpoint discovery
    FINDMNT_NOT_FOUND = "findmnt-not-found"

    # Needed when any volume on this host has mount config (udisks backend)
    UDISKSCTL_NOT_FOUND = "udisksctl-not-found"
    UDISKSD_NOT_RUNNING = "udisksd-not-running"
    LSBLK_NOT_FOUND = "lsblk-not-found"


INACTIVE_SSH_ERRORS: frozenset[SshEndpointErrorKind] = frozenset(
    {
        SshEndpointErrorKind.UNREACHABLE,
        SshEndpointErrorKind.LOCATION_EXCLUDED,
    },
)


ENGINE_TOOL_ERRORS: frozenset[SshEndpointErrorKind] = frozenset(
    {
        SshEndpointErrorKind.RSYNC_NOT_FOUND,
        SshEndpointErrorKind.RSYNC_TOO_OLD,
    },
)
"""Errors that block only the syncs whose engine uses the tool.

The host itself works: its volumes are still checked, and its other syncs run.
"""


class SshEndpointWarningKind(enum.StrEnum):
    """
    Host-level findings worth fixing that do not make the endpoint inactive.

    Kept apart from ``SshEndpointErrorKind`` so they never reach ``active`` or
    the strictness policy: ``check`` and ``troubleshoot`` display them, and
    nothing else reads them.
    """

    # Btrfs-backed mount volumes: udisks mounts btrfs without its btrfs
    # module, but cannot manage btrfs-specific features.
    UDISKS_BTRFS_MODULE_MISSING = "udisks-btrfs-module-missing"


@dataclass(frozen=True)
class SshEndpointToolNeeds:
    """
    What tools are required on this SSH endpoint, derived from config.

    Computed by ``checks.py`` by scanning volumes and endpoints on this host.
    """

    has_rsync_syncs: bool = True
    """Whether rsync is needed: any host is assumed to need it, unless every sync on it
    runs something else."""
    has_btrfs_endpoints: bool = False
    """Any sync endpoint on a volume using this host has btrfs snapshots."""
    has_zfs_endpoints: bool = False
    """Any sync endpoint on a volume using this host has ZFS snapshots."""
    has_snapshot_endpoints: bool = False
    """Any sync endpoint on a volume using this host has snapshots (stat is needed
    whatever the engine)."""
    has_mount_volumes: bool = False
    """Any volume on this host has mount config (needs udisks tools)."""
    has_btrfs_mount: bool = False
    """Any mount-managed volume on this host is on btrfs (needs the udisks
    btrfs module)."""


class HostToolCapabilities(BaseModel):
    """Host-level tool availability, probed once per SSH endpoint."""

    model_config = ConfigDict(frozen=True)

    has_rsync: bool
    rsync_version_ok: bool
    has_btrfs: bool
    has_stat: bool
    has_findmnt: bool
    has_zfs: bool = False
    missing_programs: tuple[str, ...] = ()
    """The programs that syncs on this host say they need, and that it lacks."""


class SshEndpointDiagnostics(BaseModel):
    """
    Observed state of an SSH endpoint (or implicit localhost).

    Pure diagnostics — no interpretation of what constitutes an error.
    ``SshEndpointStatus.from_diagnostics`` translates these into
    ``SshEndpointErrorKind`` values using ``SshEndpointToolNeeds``.
    """

    model_config = ConfigDict(frozen=True)

    location_excluded: bool = False
    """Whether all SSH endpoints for this volume were excluded by location
    filter.  Only meaningful for remote volumes."""
    ssh_reachable: bool | None = None
    """``None`` for implicit localhost (always reachable)."""
    ssh_auth_failed: bool = False
    """The host answered but refused authentication or failed host key
    verification.  Only meaningful when ``ssh_reachable`` is ``False``."""
    ssh_error: str | None = None
    """First line of the connection error, when the connection failed."""
    host_tools: HostToolCapabilities | None = None
    """``None`` when the host is unreachable or excluded."""
    mount_tools: MountToolCapabilities | None = None
    """``None`` when no volumes on this host have mount config,
    or when the host is unreachable."""


_NO_TOOL_NEEDS = SshEndpointToolNeeds()
"""Shared default for endpoints with no tool requirements.
Safe to share because ``SshEndpointToolNeeds`` is frozen."""


class SshEndpointStatus(BaseModel):
    """An SSH endpoint's diagnostics, and the errors and warnings they mean."""

    model_config = ConfigDict(frozen=True)

    slug: str
    """SSH endpoint slug, or ``\"localhost\"`` for local volumes."""
    diagnostics: SshEndpointDiagnostics
    errors: list[SshEndpointErrorKind]
    warnings: list[SshEndpointWarningKind] = []
    """Non-fatal findings; never affect ``active``."""

    @computed_field
    @property
    def active(self) -> bool:
        """Return whether the SSH endpoint has no errors."""
        return not self.errors

    @property
    def usable(self) -> bool:
        """Return whether volumes can be used through it, with some tools maybe not."""
        return set(self.errors) <= ENGINE_TOOL_ERRORS

    @property
    def lacks_engine_tool(self) -> bool:
        """Return whether a tool that some syncs need is missing or too old."""
        return not ENGINE_TOOL_ERRORS.isdisjoint(self.errors)

    @staticmethod
    def from_diagnostics(
        slug: str,
        diagnostics: SshEndpointDiagnostics,
        needs: SshEndpointToolNeeds = _NO_TOOL_NEEDS,
    ) -> SshEndpointStatus:
        """
        Build the status from the diagnostics.

        A missing tool is an error only when *needs* says something on this host uses
        it. A missing program of a command sync is that sync's error, not the host's.
        """
        return SshEndpointStatus(
            slug=slug,
            diagnostics=diagnostics,
            errors=_ssh_endpoint_errors(diagnostics, needs),
            warnings=_ssh_endpoint_warnings(diagnostics, needs),
        )


def _ssh_endpoint_errors(
    diag: SshEndpointDiagnostics,
    needs: SshEndpointToolNeeds,
) -> list[SshEndpointErrorKind]:
    match diag:
        case SshEndpointDiagnostics(location_excluded=True):
            return [SshEndpointErrorKind.LOCATION_EXCLUDED]
        case SshEndpointDiagnostics(ssh_reachable=False, ssh_auth_failed=True):
            return [SshEndpointErrorKind.AUTH_FAILED]
        case SshEndpointDiagnostics(ssh_reachable=False):
            return [SshEndpointErrorKind.UNREACHABLE]
        case SshEndpointDiagnostics(host_tools=HostToolCapabilities() as tools):
            # findmnt is needed both by btrfs endpoints and by mount
            # management: report it once when both need it.
            return list(
                dict.fromkeys(
                    [
                        *(_ssh_rsync_errors(tools) if needs.has_rsync_syncs else []),
                        *_ssh_snapshot_tool_errors(tools, needs),
                        *(
                            _ssh_mount_tool_errors(diag.mount_tools, needs)
                            if diag.mount_tools is not None
                            else []
                        ),
                    ],
                ),
            )
        case _:
            return []


def _ssh_endpoint_warnings(
    diag: SshEndpointDiagnostics,
    needs: SshEndpointToolNeeds,
) -> list[SshEndpointWarningKind]:
    return (
        [SshEndpointWarningKind.UDISKS_BTRFS_MODULE_MISSING]
        if diag.mount_tools is not None
        and needs.has_mount_volumes
        and needs.has_btrfs_mount
        and diag.mount_tools.has_btrfs_module is False
        else []
    )


def _ssh_rsync_errors(tools: HostToolCapabilities) -> list[SshEndpointErrorKind]:
    match (tools.has_rsync, tools.rsync_version_ok):
        case (False, _):
            return [SshEndpointErrorKind.RSYNC_NOT_FOUND]
        case (True, False):
            return [SshEndpointErrorKind.RSYNC_TOO_OLD]
        case _:
            return []


def _ssh_snapshot_tool_errors(
    tools: HostToolCapabilities,
    needs: SshEndpointToolNeeds,
) -> list[SshEndpointErrorKind]:
    return [
        *(
            [SshEndpointErrorKind.BTRFS_NOT_FOUND]
            if needs.has_btrfs_endpoints and not tools.has_btrfs
            else []
        ),
        *(
            [SshEndpointErrorKind.ZFS_NOT_FOUND]
            if needs.has_zfs_endpoints and not tools.has_zfs
            else []
        ),
        *(
            [SshEndpointErrorKind.STAT_NOT_FOUND]
            if needs.has_snapshot_endpoints and not tools.has_stat
            else []
        ),
        *(
            [SshEndpointErrorKind.FINDMNT_NOT_FOUND]
            if needs.has_btrfs_endpoints and not tools.has_findmnt
            else []
        ),
    ]


def _ssh_mount_tool_errors(
    mount_tools: MountToolCapabilities,
    needs: SshEndpointToolNeeds,
) -> list[SshEndpointErrorKind]:
    """
    Return the errors for the mount tools a mount-managed host lacks.

    A mount-managed host needs ``udisksctl`` + a running ``udisksd`` (for
    unlock/mount/lock), ``findmnt`` (mountpoint discovery), and ``lsblk``
    (cleartext-device discovery).  The udisks btrfs module that btrfs-backed
    mount volumes want is a warning (see ``_ssh_endpoint_warnings``).
    """
    if not needs.has_mount_volumes:
        return []
    return [
        *(
            [SshEndpointErrorKind.UDISKSCTL_NOT_FOUND]
            if mount_tools.has_udisksctl is False
            else []
        ),
        *(
            [SshEndpointErrorKind.UDISKSD_NOT_RUNNING]
            if mount_tools.has_udisksctl is True
            and mount_tools.udisksd_running is False
            else []
        ),
        *(
            [SshEndpointErrorKind.FINDMNT_NOT_FOUND]
            if mount_tools.has_findmnt is False
            else []
        ),
        # lsblk is only *used* for encrypted volumes today — discovering the
        # unlocked cleartext mapper (see disks.detection.discover_cleartext_device).
        # We deliberately gate it on has_mount_volumes (any mount-managed volume)
        # rather than encrypted-only: lsblk is core util-linux and present
        # wherever udisks is, so the broader check never false-alarms, and it
        # leaves room for plausible future uses across all mount-managed volumes —
        # pre-mount introspection (lsblk -o FSTYPE/SIZE/MODEL), label/partition
        # resolution, multi-device btrfs enumeration, or a richer `disks status`
        # block-device tree.
        *(
            [SshEndpointErrorKind.LSBLK_NOT_FOUND]
            if mount_tools.has_lsblk is False
            else []
        ),
    ]
