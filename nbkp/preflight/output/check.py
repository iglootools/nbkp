"""The human-readable report of ``nbkp preflight check``."""

from collections.abc import Sequence

from rich.console import Group, RenderableType
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from nbkp.config import (
    LOCAL_HOST_SLUG,
    Config,
    LocalVolume,
    RemoteVolume,
    SshEndpointSlug,
    SyncSlug,
    VolumeSlug,
)
from nbkp.config.output import (
    format_mount_summary,
    format_volume_display,
    sync_destination_display,
    sync_options_summary,
    sync_source_display,
)
from nbkp.fsprotocol import DEVNULL_TARGET
from nbkp.identity.findings import IdentityFindings
from nbkp.policy import Severity, Strictness
from nbkp.preflight.output.commands import SuggestedCommands
from nbkp.preflight.output.formatting import (
    check,
    format_capabilities,
    format_mount_status,
    join_text,
    status_text,
)
from nbkp.preflight.output.identity import format_identity
from nbkp.preflight.output.messages import format_problem, format_problems
from nbkp.preflight.output.suggestions import format_suggestions
from nbkp.preflight.output.warnings import format_warnings
from nbkp.preflight.severity import severity_for_errors
from nbkp.preflight.status.endpoint import (
    DestinationEndpointDiagnostics,
    DestinationEndpointErrorKind,
    LatestSymlinkState,
    SourceEndpointErrorKind,
    ZfsDiagnostics,
)
from nbkp.preflight.status.ssh import INACTIVE_SSH_ERRORS, SshEndpointStatus
from nbkp.preflight.status.sync import SyncStatus
from nbkp.preflight.status.volume import VolumeStatus
from nbkp.preflight.strictness import severity_of_sync
from nbkp.preflight.suggestions import Suggestion
from nbkp.preflight.warnings import find_warnings
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.theme import severity_style, severity_symbol


def _format_latest(
    latest: LatestSymlinkState,
    *,
    not_found: SourceEndpointErrorKind | DestinationEndpointErrorKind,
    invalid: SourceEndpointErrorKind | DestinationEndpointErrorKind,
    unreadable: SourceEndpointErrorKind | DestinationEndpointErrorKind,
    strictness: Strictness,
) -> Text:
    """
    Format the ``latest`` symlink item.

    A missing ``latest`` is classified as *not_found*, one pointing at no snapshot as
    *invalid*, one that could not be read as *unreadable*, its severity set by
    *strictness*.
    """
    match latest:
        case LatestSymlinkState(unreadable=str()):
            return check(
                ok=False,
                label="latest",
                fail_error=unreadable,
                strictness=strictness,
            )
        case LatestSymlinkState(exists=True, raw_target=str() as target) if (
            target == DEVNULL_TARGET or latest.target_valid is True
        ):
            return check(ok=True, label=f"latest → {target}")
        case LatestSymlinkState(exists=True, raw_target=str() as target):
            return check(
                ok=False,
                label=f"latest → {target}",
                fail_error=invalid,
                strictness=strictness,
            )
        case _:
            return check(
                ok=False,
                label="latest",
                fail_error=not_found,
                strictness=strictness,
            )


def _format_volume_issues(vol_status: VolumeStatus, strictness: Strictness) -> Text:
    severity = severity_for_errors(vol_status.errors, strictness)
    if severity is Severity.OK:
        severity = Severity.ERROR
    reason = format_problems(vol_status.errors)
    symbol = severity_symbol(severity)
    label = f"{symbol}volume ({reason})" if reason else f"{symbol}volume"
    return Text(label, style=severity_style(severity))


def _format_source_diagnostics(ss: SyncStatus, strictness: Strictness) -> Text:
    """
    Format the source column's diagnostics.

    Endpoint-level items are not computed on an inactive volume, so the volume's own
    issues are shown instead.
    """
    src_ep = ss.source_endpoint_status
    if src_ep is None:
        return Text("")
    if not src_ep.volume_status.active:
        return _format_volume_issues(src_ep.volume_status, strictness)
    diag = src_ep.diagnostics
    if diag is None:
        return Text("")
    items = [
        check(
            ok=diag.sentinel_exists,
            label="sentinel",
            fail_error=(
                SourceEndpointErrorKind.IN_PLACE_SNAPSHOTS_NOT_SET_UP
                if SourceEndpointErrorKind.IN_PLACE_SNAPSHOTS_NOT_SET_UP
                in src_ep.errors
                else SourceEndpointErrorKind.SENTINEL_NOT_FOUND
            ),
            strictness=strictness,
        ),
        *(
            [
                check(
                    ok=diag.snapshot_dirs.exists,
                    label="snapshots/",
                    fail_error=SourceEndpointErrorKind.SNAPSHOTS_DIR_NOT_FOUND,
                    strictness=strictness,
                ),
            ]
            if diag.snapshot_dirs is not None
            else []
        ),
        *(
            [
                _format_latest(
                    diag.latest,
                    not_found=SourceEndpointErrorKind.LATEST_SYMLINK_NOT_FOUND,
                    invalid=SourceEndpointErrorKind.LATEST_SYMLINK_INVALID,
                    unreadable=SourceEndpointErrorKind.LATEST_SYMLINK_UNREADABLE,
                    strictness=strictness,
                ),
            ]
            if diag.latest is not None
            else []
        ),
    ]
    return join_text(items)


def _format_destination_diagnostics(ss: SyncStatus, strictness: Strictness) -> Text:
    """
    Format the destination column's diagnostics.

    Endpoint-level items are not computed on an inactive volume, so the volume's own
    issues are shown instead.
    """
    dst_ep = ss.destination_endpoint_status
    if dst_ep is None:
        return Text("")
    not_set_up = DestinationEndpointErrorKind.IN_PLACE_SNAPSHOTS_NOT_SET_UP
    if not dst_ep.volume_status.active:
        return _format_volume_issues(dst_ep.volume_status, strictness)
    diag = dst_ep.diagnostics
    if diag is None:
        return Text("")
    return join_text(
        [
            check(
                ok=diag.sentinel_exists,
                label="sentinel",
                fail_error=(
                    not_set_up
                    if not_set_up in dst_ep.errors
                    else DestinationEndpointErrorKind.SENTINEL_NOT_FOUND
                ),
                strictness=strictness,
            ),
            # Without the sentinel the directory may not exist, and the status
            # layer suppresses NOT_WRITABLE: so does this column.
            *(
                [
                    check(
                        ok=diag.endpoint_writable,
                        label="writable",
                        fail_error=DestinationEndpointErrorKind.NOT_WRITABLE,
                        strictness=strictness,
                    ),
                ]
                if diag.sentinel_exists
                else []
            ),
            *_destination_snapshot_items(diag, strictness),
            *(
                Text(
                    f"{severity_symbol(Severity.WARNING)}{format_problem(w)}",
                    style=severity_style(Severity.WARNING),
                )
                for w in dst_ep.warnings
            ),
        ],
    )


def _destination_snapshot_items(
    diag: DestinationEndpointDiagnostics,
    strictness: Strictness,
) -> list[Text]:
    return [
        *(_capture_items(diag, strictness) if diag.capture is not None else []),
        *(
            [
                check(
                    ok=diag.staging.exists,
                    label="staging/",
                    fail_error=DestinationEndpointErrorKind.STAGING_NOT_FOUND,
                    strictness=strictness,
                ),
            ]
            if diag.staging is not None
            else []
        ),
        *(
            [
                check(
                    ok=diag.staging.is_subvolume,
                    label="staging-subvolume",
                    fail_error=DestinationEndpointErrorKind.STAGING_NOT_BTRFS_SUBVOLUME,
                    strictness=strictness,
                ),
            ]
            if diag.staging is not None and diag.staging.is_subvolume is not None
            else []
        ),
        *(
            _zfs_items(diag.zfs, strictness, in_place=diag.capture is not None)
            if diag.zfs is not None
            else []
        ),
        *(
            [
                check(
                    ok=diag.snapshot_dirs.exists
                    and diag.snapshot_dirs.links_to_zfs is not False,
                    label="snapshots/",
                    fail_error=(
                        DestinationEndpointErrorKind.SNAPSHOTS_DIR_NOT_FOUND
                        if diag.snapshot_dirs.links_to_zfs is None
                        else DestinationEndpointErrorKind.SNAPSHOTS_NOT_ZFS_LINK
                    ),
                    strictness=strictness,
                ),
            ]
            if diag.snapshot_dirs is not None
            else []
        ),
        *(
            [
                _format_latest(
                    diag.latest,
                    not_found=DestinationEndpointErrorKind.LATEST_SYMLINK_NOT_FOUND,
                    invalid=DestinationEndpointErrorKind.LATEST_SYMLINK_INVALID,
                    unreadable=DestinationEndpointErrorKind.LATEST_SYMLINK_UNREADABLE,
                    strictness=strictness,
                ),
            ]
            if diag.latest is not None
            else []
        ),
    ]


def _capture_items(
    diag: DestinationEndpointDiagnostics,
    strictness: Strictness,
) -> list[Text]:
    """Format whether the source can be captured, once it is there."""
    capture = diag.capture
    if capture is None or not capture.exists:
        return []
    checks = [
        (
            capture.is_subvolume,
            "source-subvolume",
            DestinationEndpointErrorKind.FOLDER_NOT_BTRFS_SUBVOLUME,
        ),
        (
            capture.owned if capture.is_subvolume is True else None,
            "source-owned",
            DestinationEndpointErrorKind.FOLDER_NOT_OWNED,
        ),
        (
            not capture.other_filesystems,
            "source-on-one-filesystem",
            DestinationEndpointErrorKind.FOLDER_HOLDS_FILESYSTEMS,
        ),
    ]
    return [
        check(ok=ok, label=label, fail_error=error, strictness=strictness)
        for ok, label, error in checks
        if ok is not None
    ]


def _zfs_items(
    zfs: ZfsDiagnostics,
    strictness: Strictness,
    *,
    in_place: bool,
) -> list[Text]:
    return [
        check(
            ok=zfs.is_dataset_root or zfs.snapdir == "disabled",
            label="source-dataset" if in_place else "staging-dataset",
            fail_error=(
                DestinationEndpointErrorKind.FOLDER_NOT_ZFS_DATASET
                if in_place
                else DestinationEndpointErrorKind.STAGING_NOT_ZFS_DATASET
            ),
            strictness=strictness,
        ),
        check(
            ok=not zfs.permissions_missing,
            label="zfs-permissions",
            fail_error=DestinationEndpointErrorKind.ZFS_PERMISSIONS_MISSING,
            strictness=strictness,
        ),
    ]


def _ssh_status_text(status: SshEndpointStatus | None, strictness: Strictness) -> Text:
    match status:
        case None:
            return Text("")
        case SshEndpointStatus():
            return Text.assemble(
                status_text(
                    active=status.active,
                    errors=status.errors,
                    severity=severity_for_errors(status.errors, strictness),
                ),
                *(
                    (
                        f", {severity_symbol(Severity.WARNING)}{format_problem(w)}",
                        severity_style(Severity.WARNING),
                    )
                    for w in status.warnings
                ),
            )


def _localhost_row(
    status: SshEndpointStatus | None,
    strictness: Strictness,
) -> list[tuple[RenderableType, ...]]:
    """
    Return the implicit localhost endpoint's row, only when it has findings.

    Local volumes run their tools here (rsync, btrfs, udisks…), so its tool
    errors must be visible next to the configured endpoints.
    """
    return (
        [
            (
                LOCAL_HOST_SLUG,
                Text("this machine", style="dim"),
                "",
                "",
                "",
                "",
                "",
                _ssh_status_text(status, strictness),
            ),
        ]
        if status is not None and (status.errors or status.warnings)
        else []
    )


def _build_ssh_endpoints_section(
    config: Config,
    ssh_endpoint_statuses: dict[SshEndpointSlug, SshEndpointStatus],
    strictness: Strictness,
) -> list[RenderableType]:
    localhost = _localhost_row(ssh_endpoint_statuses.get(LOCAL_HOST_SLUG), strictness)
    if not config.ssh_endpoints and not localhost:
        return []
    table = Table(title="SSH Endpoints:")
    table.add_column("Name", style="bold")
    table.add_column("Host")
    table.add_column("Port")
    table.add_column("User")
    table.add_column("Key")
    table.add_column("Proxy Jump")
    table.add_column("Locations")
    table.add_column("Status")

    for row in localhost:
        table.add_row(*row)
    for server in config.ssh_endpoints.values():
        # Host / user / key / paths are free-form config values; Text keeps a
        # bracket in one of them from being read as a style tag.
        table.add_row(
            server.slug,
            Text(server.host),
            str(server.port),
            Text(server.user or ""),
            Text(server.key or ""),
            ", ".join(server.proxy_jump_chain) or "",
            Text(", ".join(server.location_list)),
            _ssh_status_text(ssh_endpoint_statuses.get(server.slug), strictness),
        )

    return [table, Text("")]


def _build_volumes_section(
    vol_statuses: dict[VolumeSlug, VolumeStatus],
    resolved_endpoints: ResolvedEndpoints,
    strictness: Strictness,
) -> list[RenderableType]:
    table = Table(title="Volumes:")
    table.add_column("Name", style="bold")
    table.add_column("Type")
    table.add_column("SSH Endpoint")
    table.add_column("URI")
    table.add_column("Mount Config")
    table.add_column("Mount Diagnostics")
    table.add_column("Capabilities")
    table.add_column("Status")

    for vs in vol_statuses.values():
        vol = vs.config
        caps = vs.diagnostics.capabilities if vs.diagnostics else None
        mount_caps = caps.mount if caps else None
        match vol:
            case RemoteVolume():
                vol_type = "remote"
                ep = resolved_endpoints.get(vol.slug)
                ssh_ep = ep.server.slug if ep else vol.ssh_endpoint
            case LocalVolume():
                vol_type = "local"
                ssh_ep = ""
        table.add_row(
            vs.slug,
            vol_type,
            ssh_ep,
            Text(format_volume_display(vol, resolved_endpoints)),
            format_mount_summary(vol.mount),
            format_mount_status(mount_caps, vol.mount, strictness),
            format_capabilities(caps),
            status_text(
                active=vs.active,
                errors=vs.errors,
                severity=severity_for_errors(vs.errors, strictness),
            ),
        )

    return [table, Text("")]


def _build_syncs_section(
    sync_statuses: dict[SyncSlug, SyncStatus],
    config: Config,
    strictness: Strictness,
) -> list[RenderableType]:
    table = Table(title="Syncs:")
    table.add_column("Name", style="bold")
    table.add_column("Source")
    table.add_column("Destination")
    table.add_column("Options")
    table.add_column("Src Diagnostics")
    table.add_column("Dst Diagnostics")
    table.add_column("Status")

    for ss in sync_statuses.values():
        table.add_row(
            ss.slug,
            Text(sync_source_display(ss.config, config)),
            Text(sync_destination_display(ss.config, config)),
            sync_options_summary(ss.config, config),
            _format_source_diagnostics(ss, strictness),
            _format_destination_diagnostics(ss, strictness),
            status_text(
                active=ss.active,
                errors=ss.errors,
                severity=severity_of_sync(ss, strictness),
            ),
        )

    return [table]


def _build_orphan_warnings_section(
    config: Config,
) -> list[RenderableType]:
    warnings = [
        *[
            f"SSH endpoint '{slug}' is not referenced by any volume"
            for slug in config.orphan_ssh_endpoints()
        ],
        *[
            f"Volume '{slug}' is not referenced by any sync endpoint"
            for slug in config.orphan_volumes()
        ],
        *[
            f"Service '{slug}' is not referenced by any sync"
            for slug in config.orphan_services()
        ],
        *[
            f"Sync endpoint '{slug}' is not referenced by any sync"
            for slug in config.orphan_sync_endpoints()
        ],
    ]
    if not warnings:
        return []
    text = Text("\n").join(
        Text.assemble(("warning: ", "yellow bold"), warning) for warning in warnings
    )
    return [Text(""), text]


def build_check_sections(
    ssh_statuses: dict[SshEndpointSlug, SshEndpointStatus],
    vol_statuses: dict[VolumeSlug, VolumeStatus],
    sync_statuses: dict[SyncSlug, SyncStatus],
    config: Config,
    resolved_endpoints: ResolvedEndpoints,
    *,
    strictness: Strictness = Strictness.IGNORE_INACTIVE,
) -> list[RenderableType]:
    """
    Return the report's sections: SSH endpoints, volumes, syncs, then warnings.

    The warnings name the SSH endpoints, volumes and sync endpoints nothing uses.
    *strictness* decides which problems show as errors rather than as warnings.
    """
    return [
        *_build_ssh_endpoints_section(config, ssh_statuses, strictness),
        *_build_volumes_section(vol_statuses, resolved_endpoints, strictness),
        *_build_syncs_section(sync_statuses, config, strictness),
        *_build_orphan_warnings_section(config),
    ]


def format_human_check(
    ssh_statuses: dict[SshEndpointSlug, SshEndpointStatus],
    vol_statuses: dict[VolumeSlug, VolumeStatus],
    sync_statuses: dict[SyncSlug, SyncStatus],
    config: Config,
    *,
    resolved_endpoints: ResolvedEndpoints,
    wrap_in_panel: bool = True,
    strictness: Strictness = Strictness.IGNORE_INACTIVE,
    invocation: SuggestedCommands,
    suggestions: Sequence[Suggestion] = (),
    identity: IdentityFindings | None = None,
    dry_run: bool = False,
) -> RenderableType:
    """
    Format the human-readable check report.

    *invocation* carries the config path and endpoint flags so the ``troubleshoot``
    suggestion can be copy-pasted as-is. *identity* is what was found of the lock, whose
    conflicts only warn on *dry_run*. *suggestions* come last, as nothing is wrong
    without them.
    """
    sections = Group(
        *build_check_sections(
            ssh_statuses,
            vol_statuses,
            sync_statuses,
            config,
            resolved_endpoints,
            strictness=strictness,
        ),
        *format_identity(identity, dry_run=dry_run),
        *_troubleshoot_hint(ssh_statuses, sync_statuses, identity, invocation),
        *format_warnings(find_warnings(config, sync_statuses)),
        *format_suggestions(suggestions, invocation),
    )
    return (
        Panel(
            sections,
            title="[bold]Preflight Checks[/bold]",
            border_style="cyan",
            padding=(0, 1),
        )
        if wrap_in_panel
        else sections
    )


def _troubleshoot_hint(
    ssh_statuses: dict[SshEndpointSlug, SshEndpointStatus],
    sync_statuses: dict[SyncSlug, SyncStatus],
    identity: IdentityFindings | None,
    invocation: SuggestedCommands,
) -> list[RenderableType]:
    needs_attention = (
        any(not s.active for s in sync_statuses.values())
        or (identity is not None and identity.has_conflicts)
        or any(
            (set(s.errors) - INACTIVE_SSH_ERRORS) or s.warnings
            for s in ssh_statuses.values()
        )
        or any(
            s.destination_endpoint_status is not None
            and s.destination_endpoint_status.warnings
            for s in sync_statuses.values()
        )
    )
    return (
        [
            Text(""),
            Text.assemble(
                "Run ",
                (invocation.troubleshoot_command(), "bold"),
                " for detailed remediation steps.",
            ),
        ]
        if needs_attention
        else []
    )
