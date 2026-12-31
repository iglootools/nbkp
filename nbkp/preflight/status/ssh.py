"""Layer 1 — SSH endpoint: reachability and host tool availability."""

import enum
from collections.abc import Mapping
from dataclasses import dataclass
from typing import assert_never

from pydantic import BaseModel, ConfigDict, computed_field

from nbkp.config import MountEngineName, SnapshotEngine, SshEndpointSlug
from nbkp.disks import MountToolCapabilities
from nbkp.syncengine.versions import Version


class SshEndpointErrorKind(enum.StrEnum):
    """
    Errors of an SSH endpoint, host tool availability included.

    Host tool availability errors live here because tool presence is a property of the
    host, shared by all volumes on that host.
    """

    UNREACHABLE = enum.auto()
    LOCATION_EXCLUDED = enum.auto()
    AUTH_FAILED = enum.auto()
    # nbkp supports no other system on a remote host
    NOT_LINUX = enum.auto()

    # Needed by the syncs that run rsync, and only those (see ENGINE_TOOL_ERRORS)
    RSYNC_NOT_FOUND = enum.auto()
    RSYNC_TOO_OLD = enum.auto()

    # Needed when any endpoint on this host has btrfs snapshots
    BTRFS_NOT_FOUND = enum.auto()

    # Needed when any endpoint on this host has ZFS snapshots
    ZFS_NOT_FOUND = enum.auto()

    # Needed when any endpoint on this host has snapshots
    STAT_NOT_FOUND = enum.auto()

    # Needed when any endpoint on this host has btrfs snapshots,
    # or any mount-managed volume needs mountpoint discovery
    FINDMNT_NOT_FOUND = enum.auto()

    # Needed when any volume on this host uses the udisks mount engine
    UDISKSCTL_NOT_FOUND = enum.auto()
    UDISKSD_NOT_RUNNING = enum.auto()
    LSBLK_NOT_FOUND = enum.auto()
    UDEVADM_NOT_FOUND = enum.auto()

    # Needed when udisks unlocks a VeraCrypt volume on this host
    STDIO_BRIDGE_NOT_FOUND = enum.auto()
    TCRYPT_NOT_ENABLED = enum.auto()

    # Needed when a volume on this host is an LVM logical volume
    UDISKS_LVM_MODULE_MISSING = enum.auto()
    PYTHON_NOT_FOUND = enum.auto()

    # Needed when any volume on this host uses the gocryptfs mount engine
    GOCRYPTFS_NOT_FOUND = enum.auto()
    FUSERMOUNT_NOT_FOUND = enum.auto()

    # Needed when any volume on this host uses the fscrypt mount engine
    FSCRYPT_NOT_FOUND = enum.auto()
    FSCRYPT_NOT_SET_UP = enum.auto()

    # Needed when any volume on this Mac uses a macOS mount engine
    DISKUTIL_NOT_FOUND = enum.auto()
    MACOS_TOO_OLD = enum.auto()

    # Needed when any volume on this Mac uses the veracrypt mount engine
    VERACRYPT_NOT_FOUND = enum.auto()
    VERACRYPT_WITHOUT_FUSE_T = enum.auto()
    VERACRYPT_TOO_OLD = enum.auto()


LINUX = "Linux"
"""What ``uname -s`` prints on Linux, in WSL2 too."""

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
    UDISKS_BTRFS_MODULE_MISSING = enum.auto()


@dataclass(frozen=True)
class SshEndpointToolNeeds:
    """
    What tools are required on this SSH endpoint, derived from config.

    Computed by ``checks.py`` by scanning volumes and endpoints on this host.
    """

    has_rsync_syncs: bool = True
    """Whether rsync is needed: any host is assumed to need it, unless every sync on it
    runs something else."""
    snapshot_engines: frozenset[SnapshotEngine] = frozenset()
    """The snapshot engines of the sync endpoints on the volumes using this host."""
    mount_engines: frozenset[MountEngineName] = frozenset()
    """The mount engines of the volumes on this host."""
    has_btrfs_mount: bool = False
    """Any mount-managed volume on this host is on btrfs (needs the udisks
    btrfs module)."""
    has_veracrypt_mount: bool = False
    """Any volume on this host is a VeraCrypt one that udisks unlocks."""
    has_lvm_mount: bool = False
    """Any volume on this host is an LVM logical volume (needs the udisks LVM
    module)."""
    has_inner_partition: bool = False
    """Any volume on this host is a partition inside an encrypted one (needs
    Python)."""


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
    program_versions: Mapping[str, Version] = {}
    """The versions of the programs that some sync needs a recent one of. One whose
    version could not be read is left out."""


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
    remote_os: str | None = None
    """What ``uname -s`` prints on a remote host, empty when it has no ``uname``.
    ``None`` when it was not asked: this machine, or a host that only forwards."""
    host_tools: HostToolCapabilities | None = None
    """``None`` when the host is unreachable or excluded, or does not run Linux."""
    mount_tools: MountToolCapabilities | None = None
    """``None`` when no volumes on this host have mount config,
    or when the host is unreachable."""


_NO_TOOL_NEEDS = SshEndpointToolNeeds()
"""Shared default for endpoints with no tool requirements.
Safe to share because ``SshEndpointToolNeeds`` is frozen."""


class SshEndpointStatus(BaseModel):
    """An SSH endpoint's diagnostics, and the errors and warnings they mean."""

    model_config = ConfigDict(frozen=True)

    slug: SshEndpointSlug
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
        slug: SshEndpointSlug,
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
        case SshEndpointDiagnostics(remote_os=str() as remote_os) if remote_os != LINUX:
            return [SshEndpointErrorKind.NOT_LINUX]
        case SshEndpointDiagnostics(host_tools=HostToolCapabilities() as tools):
            # Several engines need stat, and both btrfs and mount management need
            # findmnt: report each once.
            return list(
                dict.fromkeys(
                    [
                        *(_ssh_rsync_errors(tools) if needs.has_rsync_syncs else []),
                        *(
                            error
                            for engine in sorted(needs.snapshot_engines)
                            for error in _ssh_snapshot_tool_errors(tools, engine)
                        ),
                        *(
                            error
                            for engine in sorted(needs.mount_engines)
                            if diag.mount_tools is not None
                            for error in _ssh_mount_tool_errors(
                                diag.mount_tools,
                                engine,
                            )
                        ),
                        *(
                            _tcrypt_errors(diag.mount_tools)
                            if diag.mount_tools is not None
                            and needs.has_veracrypt_mount
                            else []
                        ),
                        *(
                            [SshEndpointErrorKind.UDISKS_LVM_MODULE_MISSING]
                            if diag.mount_tools is not None
                            and needs.has_lvm_mount
                            and diag.mount_tools.has_lvm_module is False
                            else []
                        ),
                        *(
                            [SshEndpointErrorKind.PYTHON_NOT_FOUND]
                            if diag.mount_tools is not None
                            and needs.has_inner_partition
                            and diag.mount_tools.has_python is False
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
    engine: SnapshotEngine,
) -> list[SshEndpointErrorKind]:
    """Return the errors for the tools of *engine* that the host lacks."""
    btrfs = [] if tools.has_btrfs else [SshEndpointErrorKind.BTRFS_NOT_FOUND]
    zfs = [] if tools.has_zfs else [SshEndpointErrorKind.ZFS_NOT_FOUND]
    stat = [] if tools.has_stat else [SshEndpointErrorKind.STAT_NOT_FOUND]
    findmnt = [] if tools.has_findmnt else [SshEndpointErrorKind.FINDMNT_NOT_FOUND]
    match engine:
        case "btrfs":
            return [*btrfs, *stat, *findmnt]
        case "zfs":
            return [*zfs, *stat]
        case "hard-link" | "reflink":
            return stat
        case _:
            assert_never(engine)


def _ssh_mount_tool_errors(
    mount_tools: MountToolCapabilities,
    engine: MountEngineName,
) -> list[SshEndpointErrorKind]:
    """Return the errors for the tools of *engine* that the host lacks."""
    match engine:
        case "udisks":
            return _udisks_tool_errors(mount_tools)
        case "apfs" | "disk-image":
            return _macos_tool_errors(mount_tools)
        case "veracrypt":
            return [
                *_macos_tool_errors(mount_tools),
                *_veracrypt_errors(mount_tools),
            ]
        case "gocryptfs":
            return _gocryptfs_errors(mount_tools)
        case "fscrypt":
            return _fscrypt_errors(mount_tools)
        case _:
            assert_never(engine)


def _macos_tool_errors(
    mount_tools: MountToolCapabilities,
) -> list[SshEndpointErrorKind]:
    """Return why the macOS engines cannot work: no Mac, or an older macOS."""
    match mount_tools:
        case MountToolCapabilities(has_diskutil=False):
            return [SshEndpointErrorKind.DISKUTIL_NOT_FOUND]
        case MountToolCapabilities(macos_supported=False):
            return [SshEndpointErrorKind.MACOS_TOO_OLD]
        case _:
            return []


def _veracrypt_errors(
    mount_tools: MountToolCapabilities,
) -> list[SshEndpointErrorKind]:
    """Return why VeraCrypt cannot open volumes on this Mac."""
    if mount_tools.has_veracrypt is False:
        return [SshEndpointErrorKind.VERACRYPT_NOT_FOUND]
    return [
        *(
            [SshEndpointErrorKind.VERACRYPT_WITHOUT_FUSE_T]
            if mount_tools.veracrypt_uses_fuse_t is False
            else []
        ),
        *(
            [SshEndpointErrorKind.VERACRYPT_TOO_OLD]
            if mount_tools.veracrypt_supported is False
            else []
        ),
    ]


def _gocryptfs_errors(
    mount_tools: MountToolCapabilities,
) -> list[SshEndpointErrorKind]:
    """Return why the folders of gocryptfs cannot be opened on the host."""
    needed = {
        SshEndpointErrorKind.GOCRYPTFS_NOT_FOUND: mount_tools.has_gocryptfs,
        SshEndpointErrorKind.FUSERMOUNT_NOT_FOUND: mount_tools.has_fusermount,
        SshEndpointErrorKind.FINDMNT_NOT_FOUND: mount_tools.has_findmnt,
    }
    return [error for error, found in needed.items() if found is False]


def _fscrypt_errors(
    mount_tools: MountToolCapabilities,
) -> list[SshEndpointErrorKind]:
    """Return why the folders of fscrypt cannot be unlocked on the host."""
    needed = {
        SshEndpointErrorKind.FSCRYPT_NOT_FOUND: mount_tools.has_fscrypt,
        SshEndpointErrorKind.FSCRYPT_NOT_SET_UP: mount_tools.fscrypt_set_up,
    }
    return [error for error, found in needed.items() if found is False]


def _udisks_tool_errors(
    mount_tools: MountToolCapabilities,
) -> list[SshEndpointErrorKind]:
    """
    Return the errors for the udisks tools a host lacks.

    A host whose drives udisks mounts needs ``udisksctl`` + a running ``udisksd`` (for
    unlock/mount/lock), ``findmnt`` (mountpoint discovery), ``lsblk``
    (cleartext-device discovery), and ``udevadm`` (waiting for udev).  The udisks
    btrfs module that btrfs-backed drives want is a warning (see
    ``_ssh_endpoint_warnings``).
    """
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
        # lsblk is only *used* for encrypted volumes: discovering the unlocked
        # cleartext mapper (see mountengine.udisks.detection.discover_cleartext_device).
        # We deliberately gate it on the udisks engine (any drive it mounts)
        # rather than encrypted-only: lsblk is core util-linux and present
        # wherever udisks is, so the broader check never false-alarms.
        *(
            [SshEndpointErrorKind.LSBLK_NOT_FOUND]
            if mount_tools.has_lsblk is False
            else []
        ),
        *(
            [SshEndpointErrorKind.UDEVADM_NOT_FOUND]
            if mount_tools.has_udevadm is False
            else []
        ),
    ]


def _tcrypt_errors(mount_tools: MountToolCapabilities) -> list[SshEndpointErrorKind]:
    """Return why udisks cannot unlock a VeraCrypt volume on a host."""
    return [
        *(
            [SshEndpointErrorKind.STDIO_BRIDGE_NOT_FOUND]
            if mount_tools.has_stdio_bridge is False
            else []
        ),
        *(
            [SshEndpointErrorKind.TCRYPT_NOT_ENABLED]
            if mount_tools.tcrypt_enabled is False
            else []
        ),
    ]
