"""
What ``preflight troubleshoot`` explains, and the facts its fixes need.

Issues are first *collected* into structured
:class:`~nbkp.preflight.issues.TroubleshootIssue` records (pure,
order-preserving, deduplicated). The facts their fixes need that take live work
to establish (the cleartext device of an unlocked LUKS container, an ``lsblk``
probe possibly over SSH; the newest snapshot of an endpoint whose ``latest`` is
broken; the polkit rule text) are then *gathered* into
:class:`~nbkp.preflight.issues.RemediationFacts`. Rendering them, for humans or
as JSON, is :mod:`nbkp.preflight.output`'s job, and does no I/O.
"""

from nbkp.config import (
    BaseSyncConfig,
    Config,
    LocalVolume,
    RemoteVolume,
    SshEndpointSlug,
    SyncConfig,
    SyncEndpoint,
    SyncEndpointSlug,
    SyncSlug,
    UdisksMountConfig,
    VolumeSlug,
    image_of,
    resolve_endpoint_path,
)
from nbkp.disks import (
    DeviceProbeError,
    LeftOver,
    find_left_over,
    resolve_target_device,
)
from nbkp.fsprotocol import NEAREST_DIR_SCRIPT, SNAPSHOTS_DIR, Snapshot
from nbkp.policy import Severity, Strictness
from nbkp.preflight.issues import (
    Layer,
    NearestDirectory,
    RemediationFacts,
    TroubleshootIssue,
)
from nbkp.preflight.severity import (
    PreflightErrorKind,
    severity_for_error,
)
from nbkp.preflight.status.endpoint import (
    DestinationEndpointErrorKind,
    DestinationEndpointStatus,
    SourceEndpointErrorKind,
    SourceEndpointStatus,
)
from nbkp.preflight.status.ssh import SshEndpointStatus
from nbkp.preflight.status.sync import SyncErrorKind, SyncStatus
from nbkp.preflight.status.volume import VolumeErrorKind, VolumeStatus
from nbkp.remote.dispatch import VolumeCommandRunner, run_on_volume
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.remote.errors import ssh_connection_errors
from nbkp.remote.probes import VolumeReadError, list_snapshot_dir

# Cascade errors are pointers to inactive lower layers — they have no
# actionable fix at their own layer, so troubleshoot skips them.
_CASCADE_ERRORS: frozenset[PreflightErrorKind] = frozenset(
    {
        VolumeErrorKind.SSH_ENDPOINT_INACTIVE,
        SourceEndpointErrorKind.VOLUME_INACTIVE,
        DestinationEndpointErrorKind.VOLUME_INACTIVE,
        SyncErrorKind.SOURCE_ENDPOINT_INACTIVE,
        SyncErrorKind.DESTINATION_ENDPOINT_INACTIVE,
    },
)


def _ssh_issues(
    ssh_statuses: dict[SshEndpointSlug, SshEndpointStatus],
    strictness: Strictness,
) -> list[TroubleshootIssue]:
    return [
        *(
            TroubleshootIssue(
                Layer.SSH_ENDPOINT,
                status.slug,
                error,
                severity_for_error(error, strictness),
                ssh_status=status,
            )
            for status in ssh_statuses.values()
            for error in status.errors
        ),
        *(
            TroubleshootIssue(
                Layer.SSH_ENDPOINT,
                status.slug,
                warning,
                Severity.WARNING,
                ssh_status=status,
            )
            for status in ssh_statuses.values()
            for warning in status.warnings
        ),
    ]


def _volume_issues(
    vol_statuses: dict[VolumeSlug, VolumeStatus],
    strictness: Strictness,
) -> list[TroubleshootIssue]:
    return [
        TroubleshootIssue(
            Layer.VOLUME,
            vs.slug,
            error,
            severity_for_error(error, strictness),
            vol_status=vs,
        )
        for vs in vol_statuses.values()
        for error in vs.errors
        if error not in _CASCADE_ERRORS
    ]


def _endpoint_issues(
    layer: Layer,
    endpoints: list[
        tuple[SourceEndpointStatus | DestinationEndpointStatus, SyncConfig]
    ],
    strictness: Strictness,
) -> list[TroubleshootIssue]:
    """
    Issues of endpoints shared by several syncs, reported once.

    Deduplicated per ``(endpoint, error)`` — the first sync using the
    endpoint provides the fix context.
    """
    candidates = [
        ((ep.endpoint_slug, error), (ep, sync))
        for ep, sync in endpoints
        for error in ep.errors
        if error not in _CASCADE_ERRORS
    ]
    first = dict(reversed(candidates))
    return [
        TroubleshootIssue(
            layer,
            slug,
            error,
            severity_for_error(error, strictness),
            sync=sync,
            dst_status=ep if isinstance(ep, DestinationEndpointStatus) else None,
        )
        for key in dict.fromkeys(key for key, _ in candidates)
        for slug, error in [key]
        for ep, sync in [first[key]]
    ]


def _destination_warning_issues(
    sync_statuses: dict[SyncSlug, SyncStatus],
) -> list[TroubleshootIssue]:
    """Warnings of destination endpoints, reported once per endpoint."""
    candidates = [
        ((status.endpoint_slug, warning), (ss, status))
        for ss in sync_statuses.values()
        if (status := ss.destination_endpoint_status) is not None
        for warning in status.warnings
    ]
    first = dict(reversed(candidates))
    return [
        TroubleshootIssue(
            Layer.DESTINATION_ENDPOINT,
            slug,
            warning,
            Severity.WARNING,
            sync=first[key][0].config,
            dst_status=first[key][1],
        )
        for key in dict.fromkeys(key for key, _ in candidates)
        for slug, warning in [key]
    ]


def _sync_issues(
    sync_statuses: dict[SyncSlug, SyncStatus],
    strictness: Strictness,
) -> list[TroubleshootIssue]:
    return [
        TroubleshootIssue(
            Layer.SYNC,
            ss.slug,
            error,
            severity_for_error(error, strictness),
            sync=ss.config,
            missing_programs=ss.missing_programs,
            outdated_programs=ss.outdated_programs,
            missing_credentials=ss.missing_credentials,
            service_refusal=ss.service_refusal,
            refusal_kind=ss.refusal_kind,
        )
        for ss in sync_statuses.values()
        for error in ss.errors
        if error not in _CASCADE_ERRORS
    ]


def collect_issues(
    ssh_statuses: dict[SshEndpointSlug, SshEndpointStatus],
    vol_statuses: dict[VolumeSlug, VolumeStatus],
    sync_statuses: dict[SyncSlug, SyncStatus],
    strictness: Strictness = Strictness.IGNORE_INACTIVE,
) -> list[TroubleshootIssue]:
    """Every actionable issue, layer by layer, in display order."""
    return [
        *_ssh_issues(ssh_statuses, strictness),
        *_volume_issues(vol_statuses, strictness),
        *_endpoint_issues(
            Layer.SOURCE_ENDPOINT,
            [
                (status, ss.config)
                for ss in sync_statuses.values()
                if (status := ss.source_endpoint_status) is not None
            ],
            strictness,
        ),
        *_endpoint_issues(
            Layer.DESTINATION_ENDPOINT,
            [
                (status, ss.config)
                for ss in sync_statuses.values()
                if (status := ss.destination_endpoint_status) is not None
            ],
            strictness,
        ),
        *_destination_warning_issues(sync_statuses),
        *_sync_issues(sync_statuses, strictness),
    ]


# Errors whose fix names the cleartext device of an encrypted volume (an
# fstab line or a manual ``udisksctl mount``).
_NEEDS_CLEARTEXT_DEVICE: frozenset[PreflightErrorKind] = frozenset(
    {
        VolumeErrorKind.FSTAB_MOUNTPOINT_MISMATCH,
        VolumeErrorKind.MOUNT_FAILED,
        DestinationEndpointErrorKind.VOL_NOT_MOUNTED_USER_SUBVOL_RM,
    },
)


def _issue_volume(
    issue: TroubleshootIssue,
    config: Config,
) -> LocalVolume | RemoteVolume | None:
    match issue:
        case TroubleshootIssue(vol_status=VolumeStatus() as vs):
            return vs.config
        case TroubleshootIssue(
            error=DestinationEndpointErrorKind(),
            sync=BaseSyncConfig() as sync,
        ) if (endpoint := config.destination_endpoint(sync)) is not None:
            return config.volumes[endpoint.volume]
        case _:
            return None


def _discover_cleartext_device(
    vol: LocalVolume | RemoteVolume,
    mount: UdisksMountConfig,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner,
) -> str | None:
    """
    Discover the cleartext device, or ``None`` when it cannot be discovered.

    Discovery runs ``lsblk``, which this code path cannot assume exists — it
    is the *error reporting* path, reached precisely when the host is not in
    the expected state, and it also runs on machines with no udisks at all
    (e.g. ``nbkp demo output`` on macOS).  A failed probe, a missing tool or a
    dropped connection therefore degrades to "not discovered" rather than
    propagating.
    """
    try:
        device = resolve_target_device(vol, mount, resolved_endpoints, run=run)
    except (*ssh_connection_errors(), DeviceProbeError):
        return None
    return device.path if device is not None else None


# Errors whose fix points ``latest`` at the endpoint's newest snapshot.
_NEEDS_NEWEST_SNAPSHOT: frozenset[PreflightErrorKind] = frozenset(
    {
        SourceEndpointErrorKind.LATEST_SYMLINK_NOT_FOUND,
        SourceEndpointErrorKind.LATEST_SYMLINK_INVALID,
        DestinationEndpointErrorKind.LATEST_SYMLINK_NOT_FOUND,
        DestinationEndpointErrorKind.LATEST_SYMLINK_INVALID,
    },
)


def _issue_endpoint(issue: TroubleshootIssue, config: Config) -> SyncEndpoint | None:
    match issue:
        case TroubleshootIssue(
            error=SourceEndpointErrorKind(),
            sync=BaseSyncConfig() as s,
        ):
            return config.source_endpoint(s)
        case TroubleshootIssue(
            error=DestinationEndpointErrorKind(),
            sync=BaseSyncConfig() as s,
        ):
            return config.destination_endpoint(s)
        case _:
            return None


def _list_endpoint_snapshots(
    endpoint: SyncEndpoint,
    config: Config,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner,
) -> list[Snapshot] | None:
    """
    List the endpoint's snapshots, oldest first.

    ``[]`` when ``snapshots/`` is absent, and ``None`` when they could not be listed.
    Like cleartext discovery, a failure degrades instead of propagating: the fix then
    asks the user to look.
    """
    vol = config.volumes[endpoint.volume]
    if vol.path is None:
        return None
    path = f"{resolve_endpoint_path(vol, endpoint.subdir)}/{SNAPSHOTS_DIR}"
    try:
        return list_snapshot_dir(vol, path, resolved_endpoints, run=run)
    except (VolumeReadError, *ssh_connection_errors()):
        return None


def _find_newest_snapshots(
    issues: list[TroubleshootIssue],
    config: Config,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner,
) -> dict[SyncEndpointSlug, str | None]:
    """
    Map each endpoint slug to its newest snapshot name.

    ``None`` when it has none; endpoints whose snapshots could not be listed are left
    out.
    """
    endpoints = {
        ep.slug: ep
        for issue in issues
        if issue.error in _NEEDS_NEWEST_SNAPSHOT
        for ep in [_issue_endpoint(issue, config)]
        if ep is not None
    }
    listed = {
        slug: _list_endpoint_snapshots(ep, config, resolved_endpoints, run=run)
        for slug, ep in endpoints.items()
    }
    return {
        slug: snapshots[-1].name if snapshots else None
        for slug, snapshots in listed.items()
        if snapshots is not None
    }


_MISSING_IMAGE: frozenset[PreflightErrorKind] = frozenset(
    {VolumeErrorKind.IMAGE_NOT_FOUND, VolumeErrorKind.IMAGE_NOT_ON_VOLUME},
)


def _find_nearest_directory(
    vol: LocalVolume | RemoteVolume,
    image: str,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner,
) -> NearestDirectory | None:
    """Return the nearest directory that exists on the path of *image*, if known."""
    try:
        result = run(
            ["sh", "-c", NEAREST_DIR_SCRIPT, "sh", image],
            vol,
            resolved_endpoints,
            idempotent=True,
        )
    except ssh_connection_errors():
        return None
    path, _, mountpoint = result.stdout.removesuffix("\n").partition("\n")
    return (
        NearestDirectory(path, mountpoint or None)
        if result.returncode == 0 and path
        else None
    )


def _without_image(
    issues: list[TroubleshootIssue],
    config: Config,
) -> list[LocalVolume | RemoteVolume]:
    """Return the volumes whose disk image was not found."""
    return [
        vol
        for issue in issues
        if issue.error in _MISSING_IMAGE
        for vol in [_issue_volume(issue, config)]
        if vol is not None
    ]


def _find_nearest_directories(
    volumes: list[LocalVolume | RemoteVolume],
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner,
) -> dict[VolumeSlug, NearestDirectory]:
    found = {
        vol.slug: _find_nearest_directory(vol, image, resolved_endpoints, run=run)
        for vol in volumes
        if vol.mount is not None and (image := image_of(vol.mount)) is not None
    }
    return {slug: path for slug, path in found.items() if path is not None}


def _find_left_over(
    vol: LocalVolume | RemoteVolume,
    mount: UdisksMountConfig,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner,
) -> LeftOver | None:
    try:
        return find_left_over(vol, mount, resolved_endpoints, run=run)
    except (*ssh_connection_errors(), DeviceProbeError):
        return None


def _find_left_over_images(
    volumes: list[LocalVolume | RemoteVolume],
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner,
) -> dict[VolumeSlug, LeftOver]:
    found = {
        vol.slug: _find_left_over(vol, vol.mount, resolved_endpoints, run=run)
        for vol in volumes
        if isinstance(vol.mount, UdisksMountConfig)
    }
    return {slug: left for slug, left in found.items() if left is not None}


def gather_remediation_facts(
    issues: list[TroubleshootIssue],
    config: Config,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner = run_on_volume,
) -> RemediationFacts:
    """
    Gather the facts the remediations need, probing only what an issue needs.

    Only issues whose fix shows a cleartext device trigger a discovery, once per
    encrypted volume; only a missing or invalid ``latest`` triggers a snapshot
    listing, once per endpoint; only a missing disk image, a look at its path and at
    what is left of it.

    Discovery runs ``lsblk`` on the volume's host through *run*
    (:func:`remote.dispatch.run_on_volume` unless a test injects a fake).
    """
    encrypted = {
        vol.slug: (vol, vol.mount)
        for issue in issues
        if issue.error in _NEEDS_CLEARTEXT_DEVICE
        for vol in [_issue_volume(issue, config)]
        if vol is not None
        and isinstance(vol.mount, UdisksMountConfig)
        and vol.mount.encryption is not None
    }
    discovered = {
        slug: _discover_cleartext_device(vol, mount, resolved_endpoints, run=run)
        for slug, (vol, mount) in encrypted.items()
    }
    without_image = _without_image(issues, config)
    return RemediationFacts(
        cleartext_devices={
            slug: device for slug, device in discovered.items() if device is not None
        },
        nearest_directories=_find_nearest_directories(
            without_image,
            resolved_endpoints,
            run=run,
        ),
        left_over_images=_find_left_over_images(
            without_image,
            resolved_endpoints,
            run=run,
        ),
        newest_snapshots=_find_newest_snapshots(
            issues,
            config,
            resolved_endpoints,
            run=run,
        ),
    )
