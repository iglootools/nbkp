"""Render ``disks`` status, mount, umount and plan results as tables, text and JSON."""

from collections.abc import Mapping, Sequence
from dataclasses import fields

from rich.table import Table
from rich.text import Text

from nbkp.config import VolumeSlug
from nbkp.credentials.output import credential_error_message
from nbkp.disks.plan import PlanReason, PlanReasonKind, VolumePlan
from nbkp.disks.severity import (
    device_fail_severity,
    mounted_fail_severity,
    unlocked_fail_severity,
)
from nbkp.disks.status import MountStatusData, VolumeStatus, VolumeStatusKind
from nbkp.kebab import kebab
from nbkp.mountengine.restore import KeepReason
from nbkp.mountengine.results import (
    CompactFailureKind,
    CompactResult,
    LifecycleFailure,
    MountFailureKind,
    MountResult,
    UmountFailureKind,
    UmountResult,
)
from nbkp.policy import Severity, Strictness
from nbkp.theme import dry_run_labeled, severity_icon, severity_style, severity_symbol

# A row's display label.  ``Text`` when the label carries styling *and*
# caller-supplied text (an error detail, a "not managed" marker): Rich parses
# markup in a plain ``str``, so a detail containing ``[...]`` — udisksctl
# stderr, an exception message — would lose it.
type MountStatusLabel = str | Text

# How hdiutil says that there was nothing to give back.
_NOTHING_RECLAIMED = "0 bytes"

_NOT_SET_UP = "drive not set up yet: its config has no UUID"


def mount_state_icon(
    *,
    value: bool | None,
    fail_severity: Severity = Severity.ERROR,
) -> str:
    """
    Format a mount state value as checkmark, cross/warning, or dash.

    ``fail_severity`` lets callers downgrade a ``False`` value to a
    warning (orange) when the observation is non-fatal (e.g. a drive
    not being plugged in is observation noise, not a real failure).
    """
    match value:
        case True:
            return severity_icon(Severity.OK)
        case False:
            return severity_icon(fail_severity)
        case None:
            return "\u2014"


def build_mount_status_table(
    statuses: Sequence[tuple[MountStatusLabel, MountStatusData]],
    *,
    title: str = "Volume Mount Status:",
    strictness: Strictness = Strictness.IGNORE_INACTIVE,
) -> Table:
    """
    Build a Rich table showing mount status for each volume.

    ``False`` cells are disambiguated by ``mount_failure_reason`` via
    the shared ``{device,unlocked,mounted}_fail_severity`` helpers, which
    are also used by ``preflight.output.formatting.format_mount_status``
    so the two displays stay in sync.
    """
    table = Table(title=title)
    table.add_column("Name", style="bold")
    table.add_column("Device")
    table.add_column("Unlocked")
    table.add_column("Mounted")
    for slug, status in statuses:
        reason = status.mount_failure_reason
        table.add_row(
            slug,
            mount_state_icon(
                value=status.device_present,
                fail_severity=device_fail_severity(strictness),
            ),
            mount_state_icon(
                value=status.unlocked,
                fail_severity=unlocked_fail_severity(reason, strictness),
            ),
            mount_state_icon(
                value=status.mounted,
                fail_severity=mounted_fail_severity(reason, strictness),
            ),
        )
    return table


def error_label(name: str, detail: str | None) -> Text:
    """
    Fold an error detail into the volume's display name (red).

    Assembled as ``Text`` rather than a markup string: *detail* is external
    text (an exception message, udisksctl's stderr) that Rich would otherwise
    parse for ``[...]`` style tags.
    """
    if detail is None:
        return Text(name)
    else:
        return Text.assemble(
            name,
            " ",
            (
                f"{severity_symbol(Severity.ERROR)} {detail}",
                severity_style(Severity.ERROR),
            ),
        )


def volume_status_detail(status: VolumeStatus) -> str | None:
    """Why a volume was not probed, as one line; ``None`` when it was."""
    match status.kind:
        case VolumeStatusKind.PROBED:
            return None
        case VolumeStatusKind.UNREACHABLE:
            return f"unreachable: {status.error_message}"
        case VolumeStatusKind.TOOL_NOT_INSTALLED:
            return f"{status.missing_tool} not installed"
        case VolumeStatusKind.NOT_MANAGED:
            return "not managed"
        case VolumeStatusKind.LOCATION_EXCLUDED:
            return "location excluded"


def format_volume_status_label(name: str, status: VolumeStatus) -> Text:
    """
    Format the Name cell: the display name, with why the volume was not probed.

    Dim when it was never meant to be, red when probing failed.
    """
    match status.kind, volume_status_detail(status):
        case VolumeStatusKind.NOT_MANAGED | VolumeStatusKind.LOCATION_EXCLUDED, str(
            note,
        ):
            return Text.assemble(name, " ", (f"({note})", "dim"))
        case _, detail:
            return error_label(name, detail)


def build_volume_status_table(
    statuses: Sequence[VolumeStatus],
    display_names: Mapping[VolumeSlug, str],
) -> Table:
    """
    Return the ``disks status`` table, one row per volume.

    Rows are labelled from *display_names* (keyed by slug), falling back to
    the slug.
    """
    return build_mount_status_table(
        [
            (
                format_volume_status_label(
                    display_names.get(status.volume_slug, status.volume_slug),
                    status,
                ),
                status.state,
            )
            for status in statuses
        ],
    )


def volume_status_json(status: VolumeStatus) -> dict[str, object]:
    """
    Return a volume's ``-o json`` status entry.

    Its slug, whether it was probed (``status``) and why not, and the state observed.
    """
    return {
        "volume": status.volume_slug,
        "status": status.kind,
        "device_present": status.state.device_present,
        "attached": status.state.attached,
        "unlocked": status.state.unlocked,
        "mounted": status.state.mounted,
        **{
            key: value
            for key, value in {
                "error": status.error_message,
                "missing_tool": status.missing_tool,
            }.items()
            if value is not None
        },
    }


def _step(failure: LifecycleFailure) -> str:
    return kebab(failure.step) if failure.step is not None else "command"


def _step_failed(failure: LifecycleFailure) -> str:
    return (
        f"{_step(failure)} took too long and was stopped"
        if failure.timed_out is True
        else _exited(failure)
    )


def _exited(failure: LifecycleFailure) -> str:
    return (
        f"{_step(failure)} failed (exit {failure.exit_code}): {failure.message or ''}"
    ).rstrip()


def _probe_failed(failure: LifecycleFailure) -> str:
    return (
        f"device state unknown: {failure.command} took too long and was stopped"
        if failure.timed_out is True
        else _probe_exited(failure)
    )


def _probe_exited(failure: LifecycleFailure) -> str:
    return (
        f"device state unknown: {failure.command} failed"
        f" (exit {failure.exit_code}): {failure.message or ''}"
    ).rstrip()


def _image_volumes(failure: LifecycleFailure) -> str:
    return ", ".join(
        f"{v.name or 'unnamed'} ({v.uuid or 'no UUID'})"
        for v in failure.image_volumes or ()
    )


def mount_failure_detail(result: MountResult) -> str | None:
    """Why a mount failed, as one line; ``None`` when it did not."""
    reason, failure = result.failure_reason, result.failure
    return (
        _mount_failure_detail(reason, failure)
        if reason is not None and failure is not None
        else None
    )


def _mount_failure_detail(reason: MountFailureKind, failure: LifecycleFailure) -> str:
    match reason, failure:
        case MountFailureKind.DEVICE_NOT_PRESENT, LifecycleFailure(image=str() as path):
            return f"no disk image at {path}" + (
                f", but {failure.left_over} looks like what is left of it from before"
                " its drive was pulled out"
                if failure.left_over is not None
                else ""
            )
        case (
            MountFailureKind.DEVICE_NOT_PRESENT,
            LifecycleFailure(folder=str() as path),
        ):
            return f"no encrypted folder at {path}"
        case MountFailureKind.DEVICE_NOT_PRESENT, _:
            uuid = failure.device_uuid or failure.partition_uuid
            return f"device not plugged in (UUID: {uuid})"
        case MountFailureKind.DRIVE_NOT_SET_UP, _:
            return _NOT_SET_UP
        case MountFailureKind.IMAGE_UNREADABLE, _:
            what = (
                f"an encrypted folder at {failure.folder}"
                if failure.folder is not None
                else f"a disk image at {failure.image}"
            )
            return f"cannot tell whether there is {what}" + (
                f": {failure.directory} is not searchable"
                if failure.directory is not None
                else ""
            )
        case MountFailureKind.IMAGE_LEFT_OPEN, _:
            return (
                f"the disk image {failure.image} is still open on {failure.left_over},"
                " from before its drive was pulled out: `nbkp disks umount` closes it"
            )
        case MountFailureKind.IMAGE_MISMATCH, LifecycleFailure(other_device=None):
            uuid = failure.device_uuid or failure.partition_uuid
            held = _image_volumes(failure)
            return f"no UUID {uuid} in the disk image {failure.image}" + (
                f", which holds {held}" if held else ""
            )
        case MountFailureKind.IMAGE_MISMATCH, _:
            uuid = failure.device_uuid or failure.partition_uuid
            return (
                f"UUID {uuid} is on {failure.other_device},"
                f" not in the disk image {failure.image}"
            )
        case MountFailureKind.VOLUME_UUID_MISSING, _:
            return (
                f"the disk image {failure.image} holds several volumes, so its mount"
                f" config needs a volume-uuid: {_image_volumes(failure)}"
            )
        case MountFailureKind.LOGICAL_VOLUME_NOT_FOUND, _:
            held = ", ".join(failure.logical_volumes or ())
            return (
                f"no logical volume {failure.logical_volume} in the volume it names"
            ) + (f", which holds {held}" if held else "")
        case MountFailureKind.PARTITION_NOT_FOUND, _:
            return f"no partition with the UUID {failure.volume_uuid} in it" + (
                f": that UUID is on {failure.other_device}"
                if failure.other_device is not None
                else ""
            )
        case MountFailureKind.PASSPHRASE_ID_MISSING, _:
            return f"encrypted, but its mount config has no {failure.passphrase_key}"
        case MountFailureKind.PASSPHRASE_NOT_AVAILABLE, _:
            return (
                f"passphrase '{failure.passphrase_id}' not available:"
                f" {_credential_error_line(failure)}"
            )
        case MountFailureKind.NOT_AUTHORIZED, _:
            return f"{_step(failure)} not authorized — polkit rule not configured"
        case MountFailureKind.TOOL_NOT_AVAILABLE, LifecycleFailure(step=None):
            return f"{failure.tool} not available: {failure.command} not found"
        case MountFailureKind.TOOL_NOT_AVAILABLE, _:
            return (
                f"{_step(failure)} failed — {failure.tool} not available:"
                f" {failure.message}"
            )
        case MountFailureKind.MOUNTED_ELSEWHERE, _:
            return f"mounted at {failure.mounted_at}, not at the volume's path"
        case MountFailureKind.PROBE_FAILED, _:
            return _probe_failed(failure)
        case MountFailureKind.UNREACHABLE, _:
            return f"unreachable: {failure.message}"
        case MountFailureKind.UNLOCK_FAILED, LifecycleFailure(exit_code=None):
            return "unlocked device could not be resolved"
        case MountFailureKind.ATTACH_FAILED, LifecycleFailure(exit_code=None):
            return "device of the disk image could not be resolved"
        case _:
            return _step_failed(failure)


def umount_failure_detail(result: UmountResult) -> str | None:
    """Why an umount failed, as one line; ``None`` when it did not."""
    reason, failure = result.failure_reason, result.failure
    return (
        _umount_failure_detail(reason, failure)
        if reason is not None and failure is not None
        else None
    )


def _umount_failure_detail(reason: UmountFailureKind, failure: LifecycleFailure) -> str:
    match reason:
        case UmountFailureKind.PROBE_FAILED:
            return _probe_failed(failure)
        case UmountFailureKind.UNREACHABLE:
            return f"unreachable: {failure.message}"
        case UmountFailureKind.NOT_ATTEMPTED:
            return "not attempted: the host was already unreachable when mounting"
        case UmountFailureKind.TOOL_NOT_AVAILABLE if failure.step is None:
            return f"{failure.tool} not available: {failure.command} not found"
        case UmountFailureKind.TOOL_NOT_AVAILABLE:
            return (
                f"{_step(failure)} failed — {failure.tool} not available:"
                f" {failure.message}"
            )
        case UmountFailureKind.NOT_AUTHORIZED:
            return f"{_step(failure)} not authorized — polkit rule not configured"
        case UmountFailureKind.DETACH_FAILED if failure.exit_code is None:
            return f"disk image {failure.image} still in use"
        case UmountFailureKind.IMAGE_LEFT_OPEN:
            return (
                f"{failure.left_over} looks like what is left of the disk image"
                f" {failure.image} since its drive was pulled out, but nothing tells"
                " for sure. If it is, run:"
                f" {' && '.join(failure.closing_commands or ())}"
            )
        case (
            UmountFailureKind.UNMOUNT_FAILED
            | UmountFailureKind.LOCK_FAILED
            | UmountFailureKind.DETACH_FAILED
        ):
            return _step_failed(failure)


def umount_detail(result: UmountResult) -> str | None:
    """Why an umount failed, or why it left the volume mounted or unlocked."""
    return (
        _keep_reason_text(result.kept)
        if result.kept is not None
        else umount_failure_detail(result)
    )


def _keep_reason_text(reason: KeepReason) -> str:
    match reason:
        case KeepReason.FOUND_MOUNTED:
            return "left mounted, as it was before"
        case KeepReason.FOUND_UNLOCKED:
            return "left unlocked, as it was before"
        case KeepReason.FOUND_ATTACHED:
            return "disk image left attached, as it was before"
        case KeepReason.CONTAINER_IN_USE:
            return "left unlocked: something else in it is mounted"
        case KeepReason.IMAGE_IN_USE:
            return "disk image left attached: something else in it is in use"
        case KeepReason.UMOUNT_NEVER:
            return "left mounted: its umount policy is never"
        case KeepReason.NOT_TOUCHED:
            return "nothing to undo"


def umount_failure_warning(result: UmountResult) -> str | None:
    """Describe what a failed umount leaves behind for the operator to clean up."""
    match result.failure_reason:
        case None | UmountFailureKind.NOT_ATTEMPTED:
            return None
        case UmountFailureKind.UNMOUNT_FAILED:
            return "device may still be mounted, manual umount needed"
        case UmountFailureKind.LOCK_FAILED:
            return "volume still unlocked, manual lock needed"
        case UmountFailureKind.DETACH_FAILED:
            return "disk image still attached, manual detach needed"
        case UmountFailureKind.IMAGE_LEFT_OPEN:
            return "disk image may still be open, check manually"
        case UmountFailureKind.NOT_AUTHORIZED:
            return "volume may still be mounted or unlocked, manual umount needed"
        case UmountFailureKind.PROBE_FAILED:
            return "volume may still be mounted or unlocked, check manually"
        case UmountFailureKind.UNREACHABLE | UmountFailureKind.TOOL_NOT_AVAILABLE:
            return "volume may still be mounted, manual umount needed"


def _credential_error_line(failure: LifecycleFailure) -> str | None:
    """Return the first line of the credential error's message: a detail is one line."""
    error = failure.credential_error
    return (
        credential_error_message(error).splitlines()[0]
        if error is not None
        else failure.message
    )


def _failure_json(failure: LifecycleFailure) -> dict[str, object]:
    facts: dict[str, object] = {
        f.name: value
        for f in fields(failure)
        if f.name != "credential_error"
        and (value := getattr(failure, f.name)) is not None
    }
    error = failure.credential_error
    return (
        facts
        if error is None
        else {
            **facts,
            "message": _credential_error_line(failure),
            "credential_error": error.kind,
        }
    )


def reclaimed_detail(result: CompactResult) -> str | None:
    """Return how much compacting a disk image freed, ``None`` for nothing."""
    return (
        f"{result.reclaimed} freed"
        if result.reclaimed is not None and result.reclaimed != _NOTHING_RECLAIMED
        else None
    )


def compact_failure_detail(result: CompactResult) -> str | None:
    """Why a disk image was not compacted, as one line; ``None`` when it was."""
    reason, failure = result.failure_reason, result.failure
    return (
        _compact_failure_detail(reason, failure)
        if reason is not None and failure is not None
        else None
    )


def _compact_failure_detail(
    reason: CompactFailureKind,
    failure: LifecycleFailure,
) -> str:
    match reason:
        case CompactFailureKind.NOT_COMPACTABLE:
            return "only a .sparsebundle or a .sparseimage can be compacted"
        case CompactFailureKind.IMAGE_NOT_FOUND:
            return f"no disk image at {failure.image}"
        case CompactFailureKind.ATTACHED:
            return "the disk image is in use: unmount and eject it first"
        case CompactFailureKind.ON_BATTERY:
            return "on battery, and losing power could damage the disk image"
        case CompactFailureKind.PASSPHRASE_ID_MISSING:
            return f"encrypted, but its mount config has no {failure.passphrase_key}"
        case CompactFailureKind.PASSPHRASE_NOT_AVAILABLE:
            return (
                f"passphrase '{failure.passphrase_id}' not available:"
                f" {_credential_error_line(failure)}"
            )
        case CompactFailureKind.TOOL_NOT_AVAILABLE:
            return f"{failure.tool} not installed"
        case CompactFailureKind.PROBE_FAILED:
            return _probe_failed(failure)
        case CompactFailureKind.PASSPHRASE_REFUSED | CompactFailureKind.COMPACT_FAILED:
            return _step_failed(failure)


def mount_detail(result: MountResult) -> str | None:
    """Why a mount failed, or how much compacting its disk image first freed."""
    compaction = result.compaction
    return mount_failure_detail(result) or (
        reclaimed_detail(compaction) if compaction is not None else None
    )


def mount_warning(result: MountResult) -> str | None:
    """
    Why the disk image was not compacted first, when somebody should look at it.

    Being on battery is no reason to: a later mount compacts it.
    """
    compaction = result.compaction
    return (
        f"disk image not compacted: {compact_failure_detail(compaction)}"
        if compaction is not None
        and compaction.failure_reason
        not in {None, CompactFailureKind.ON_BATTERY, CompactFailureKind.ATTACHED}
        else None
    )


def compact_result_json(result: CompactResult) -> dict[str, object]:
    """Return what came of compacting a disk image, for ``-o json``."""
    return {
        "image": result.image,
        "success": result.success,
        "reclaimed": result.reclaimed,
        **(
            {
                "failure_reason": result.failure_reason,
                "detail": compact_failure_detail(result),
                "failure": _failure_json(result.failure),
            }
            if result.failure_reason is not None and result.failure is not None
            else {}
        ),
    }


def mount_result_json(result: MountResult) -> dict[str, object]:
    """
    Return why a mount failed, and what compacting its image did, for ``-o json``.

    The reason, the rendered detail and the facts behind it. Empty for a successful
    mount of what was not to be compacted.
    """
    return {
        **(
            {
                "failure_reason": result.failure_reason,
                "detail": mount_failure_detail(result),
                "failure": _failure_json(result.failure),
            }
            if result.failure_reason is not None and result.failure is not None
            else {}
        ),
        **(
            {"compaction": compact_result_json(result.compaction)}
            if result.compaction is not None
            else {}
        ),
    }


def umount_result_json(result: UmountResult) -> dict[str, object]:
    """
    Like :func:`mount_result_json`, plus what the failure leaves behind.

    A volume left mounted or unlocked on purpose has the reason in ``kept``.
    """
    return (
        {
            "failure_reason": result.failure_reason,
            "detail": umount_failure_detail(result),
            "warning": umount_failure_warning(result),
            "failure": _failure_json(result.failure),
        }
        if result.failure_reason is not None and result.failure is not None
        else {"kept": result.kept, "detail": umount_detail(result)}
        if result.kept is not None
        else {}
    )


def format_plan_line(plan: VolumePlan, name: str) -> Text:
    """
    Format one labeled dry-run line.

    ``Would unlock, mount <name>``, ``Nothing to do``, or ``Cannot plan`` when the state
    could not be probed.
    """
    severity = Severity.ERROR if plan.probe_failed else Severity.OK
    verbs = ", ".join(map(kebab, plan.actions))
    return dry_run_labeled(
        Text.assemble(
            (severity_symbol(severity), severity_style(severity)),
            (
                f" Cannot plan {name}"
                if plan.probe_failed
                else f" Would {verbs} {name}"
                if plan.actions
                else f" Nothing to do for {name}"
            ),
            *(
                [(f" ({plan_reason_text(plan.reason)})", "dim")]
                if plan.reason is not None
                else []
            ),
        ),
    )


def plan_reason_text(reason: PlanReason) -> str:
    """Return the phrase for why a plan holds no (further) action."""
    match reason.kind:
        case PlanReasonKind.DRIVE_NOT_SET_UP:
            return _NOT_SET_UP
        case PlanReasonKind.DEVICE_NOT_PRESENT:
            return "device not plugged in"
        case PlanReasonKind.IMAGE_NOT_FOUND:
            return "no disk image"
        case PlanReasonKind.FOLDER_NOT_FOUND:
            return "no encrypted folder"
        case PlanReasonKind.IMAGE_LEFT_OPEN:
            return "still open from before its drive was pulled out"
        case PlanReasonKind.IMAGE_MISMATCH:
            return "the disk image does not hold the configured UUID"
        case PlanReasonKind.VOLUME_UUID_MISSING:
            return "the disk image holds several volumes, but no volume-uuid is set"
        case PlanReasonKind.PASSPHRASE_ID_MISSING:
            return "encrypted, but its mount config does not name the passphrase"
        case PlanReasonKind.ALREADY_MOUNTED:
            return f"already mounted at {reason.mounted_at}"
        case PlanReasonKind.NOT_MOUNTED:
            return "not mounted"
        case PlanReasonKind.STATE_UNKNOWN:
            return "device state unknown"
        case PlanReasonKind.TOOL_NOT_INSTALLED:
            return f"{reason.tool} not installed"
        case PlanReasonKind.UNREACHABLE:
            return f"unreachable: {reason.error}"


def plan_json(plans: Sequence[VolumePlan]) -> list[dict[str, object]]:
    """
    Return the plans as JSON-ready dicts for ``--output json``.

    ``reason`` is the reason's kind, and ``detail`` its rendered phrase.
    """
    return [
        {
            "volume": plan.volume_slug,
            "actions": list(plan.actions),
            "reason": plan.reason.kind if plan.reason is not None else None,
            "detail": (
                plan_reason_text(plan.reason) if plan.reason is not None else None
            ),
            "probe_failed": plan.probe_failed,
        }
        for plan in plans
    ]
