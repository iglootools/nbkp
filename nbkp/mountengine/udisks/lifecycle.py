"""
Mount and unmount one volume through udisks2 (``udisksctl``).

Mounting finds the device, or attaches a disk image to get one, unlocks a LUKS or
VeraCrypt volume and mounts the filesystem; unmounting undoes these in reverse. Around
them: the retries while udisks catches up with udev, how a failed step is
classified, and the results. :mod:`.commands` builds the commands,
:mod:`.detection` reads the device state and :mod:`.image` attaches the images.
"""

import shlex
import subprocess
import time
from collections.abc import Callable
from dataclasses import replace
from functools import partial
from typing import cast

from pydantic import SecretStr
from tenacity import (
    RetryCallState,
    Retrying,
    retry_if_exception,
    retry_if_result,
    stop_after_attempt,
    wait_chain,
    wait_fixed,
)

from nbkp.config import (
    EncryptionConfig,
    LuksEncryptionConfig,
    UdisksMountConfig,
    VeraCryptEncryptionConfig,
    Volume,
    VolumeSlug,
)
from nbkp.credentials import CredentialError, CredentialFn
from nbkp.mountengine.errors import DeviceProbeError
from nbkp.mountengine.readings import read_until
from nbkp.mountengine.restore import (
    UMOUNT_AND_LOCK,
    FoundState,
    KeepReason,
    UmountGoal,
)
from nbkp.mountengine.results import (
    LifecycleFailure,
    LifecycleStep,
    MountFailureKind,
    MountResult,
    UmountFailureKind,
    UmountResult,
    missing_local_tool,
)
from nbkp.mountengine.udisks.commands import (
    build_activate_command,
    build_deactivate_command,
    build_detach_command,
    build_enable_lvm_command,
    build_lock_command,
    build_mount_command,
    build_rescan_command,
    build_unlock_command,
    build_unmount_command,
    parse_unlocked_device,
)
from nbkp.mountengine.udisks.detection import (
    LvmContainer,
    container_device,
    detect_device_present,
    device_to_mount,
    find_cleartext_device,
    find_mount,
    find_mountpoint,
    read_lvm_container,
    read_partitions,
    settle_udev,
)
from nbkp.mountengine.udisks.device import (
    CleartextDevice,
    InnerPartition,
    LogicalVolumeDevice,
    LoopDevice,
    MountableDevice,
    VolumeDevice,
)
from nbkp.mountengine.udisks.image import (
    ImageState,
    ImageStateKind,
    attach_image,
    read_image_state,
    wait_for_image,
)
from nbkp.mountengine.udisks.left_over import OpenLoop, OwnershipSigns
from nbkp.mountengine.udisks.partitions import (
    PYTHON,
    attach_partitions,
    needs_rescan,
    read_sector_size,
)
from nbkp.mountengine.udisks.veracrypt import unlock_veracrypt
from nbkp.remote.dispatch import VolumeCommandRunner, run_on_volume
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.remote.errors import (
    describe_error,
    is_connection_lost,
    ssh_connection_errors,
)

# What the failures name when a program or the daemon it needs is missing.
_TOOL = "udisks2"

# The package of the module that opens and closes logical volumes, and what udisksd
# answers without it.
_LVM_MODULE = "udisks2-lvm2"
_MODULE_MISSING_SIGNATURE = "error initializing module"

# The exit status of a shell for a program it does not find.
_NOT_FOUND_STATUS = 127

# udisksd has no object for a logical volume that does not exist, or not yet.
_NO_OBJECT_SIGNATURE = "object does not exist at path"

# stderr fragments emitted by udisks/polkit when authorization is refused
# under ``--no-user-interaction`` (no active session, no polkit rule).
_NOT_AUTHORIZED_SIGNATURES = (
    "not authorized",
    "notauthorized",
)

# Specific to a missing binary or daemon: udisks's own errors also say "not
# found" (a missing object or device), and must not send the operator off to
# install udisks.
_UDISKS_UNAVAILABLE_SIGNATURES = (
    "command not found",  # bash: udisksctl: command not found
    "udisksctl: not found",  # dash (sh -c): udisksctl: not found
    # udisksctl 2.10 with no system bus to reach udisksd through prints
    # Error connecting to the udisks daemon: Could not connect: Connection refused
    "error connecting to the udisks daemon",
    "error connecting to the system message bus",
    "org.freedesktop.dbus.error.serviceunknown",
)

# Transient udisks races worth a brief retry. udisks learns about block devices
# from udev events, asynchronously: right after a lock, an unlock or a drive being
# plugged in it may not have an object for the device yet ("looking up object"), or
# not have probed it ("no such interface", "is not a mountable filesystem").
# "object does not exist" is the first one, when asked over D-Bus. Also
# covers slow or loaded remote hosts where udev lags. A wrong passphrase or a
# refused authorization matches none of these, so it is reported at once.
#
# "file exists" is an unlock that found the mapping a pulled-out drive left behind.
# The failed unlock makes udisks remove it, so the next attempt works.
# See "A pulled-out encrypted drive" in docs/internals.md.
_TRANSIENT_UDISKS_SIGNATURES = (
    "is not a mountable filesystem",
    "looking up object",
    _NO_OBJECT_SIGNATURE,
    "no such interface",
    "failed to activate device: file exists",
)

# About 10 s. A loaded host or a re-probe after a lock has kept udisks without an
# object for more than 4 s, the previous budget. It costs nothing when a disk is
# missing: detection reports that before any udisksctl command runs.
_UDISKS_RETRY_ATTEMPTS = 20
_UDISKS_RETRY_DELAY_S = 0.5

# What the bus answers when udisksd exits during the call, as udisksctl prints it:
# "GDBus.Error:org.freedesktop.DBus.Error.NoReply: Message recipient disconnected
# from message bus without replying". It does not cover the NoReply of a call that
# timed out, whose action may still be running. Why udisksd exits.
# See "Retries" in docs/internals.md.
_UDISKSD_GONE_SIGNATURE = "message recipient disconnected from message bus"


def run_udisks(
    command: list[str],
    volume: Volume,
    resolved_endpoints: ResolvedEndpoints,
    *,
    stdin: str | None = None,
    sleep: Callable[[float], None] = time.sleep,
    run: VolumeCommandRunner = run_on_volume,
) -> subprocess.CompletedProcess[str]:
    """Run a ``udisksctl`` command, as :func:`retry_udisks` does."""
    return retry_udisks(
        partial(run, command, volume, resolved_endpoints, stdin=stdin),
        volume,
        resolved_endpoints,
        sleep=sleep,
        run=run,
    )


def retry_udisks(
    attempt: Callable[[], subprocess.CompletedProcess[str]],
    volume: Volume,
    resolved_endpoints: ResolvedEndpoints,
    *,
    sleep: Callable[[float], None],
    run: VolumeCommandRunner,
) -> subprocess.CompletedProcess[str]:
    """
    Run *attempt*, an action of udisks, again while udisks catches up with udev.

    When the retries run out on a transient error, its stderr says so, with the
    number of attempts and how long they spanned, so a timeout reads differently
    from an immediate refusal.
    """
    return Retrying(
        stop=stop_after_attempt(_UDISKS_RETRY_ATTEMPTS),
        wait=wait_fixed(_UDISKS_RETRY_DELAY_S),
        retry=retry_if_result(_is_transient),
        before_sleep=lambda _: settle_udev(volume, resolved_endpoints, run=run),
        retry_error_callback=_noting_attempts,
        sleep=sleep,
    )(attempt)


def _noting_attempts(state: RetryCallState) -> subprocess.CompletedProcess[str]:
    """Return the last transient failure, its stderr saying how long it was retried."""
    assert state.outcome is not None  # noqa: S101 -- set once an attempt has run
    result = cast("subprocess.CompletedProcess[str]", state.outcome.result())
    waited = (state.attempt_number - 1) * _UDISKS_RETRY_DELAY_S
    note = f"(still failing after {state.attempt_number} attempts over {waited:g} s)"
    return subprocess.CompletedProcess(
        result.args,
        result.returncode,
        result.stdout,
        f"{result.stderr.rstrip()} {note}\n",
    )


def _is_transient(result: subprocess.CompletedProcess[str]) -> bool:
    """Tell whether *result* failed with one of udisks' transient errors."""
    stderr = result.stderr.lower()
    return result.returncode != 0 and any(
        sig in stderr for sig in _TRANSIENT_UDISKS_SIGNATURES
    )


def _classify_udisks_failure[K: (MountFailureKind, UmountFailureKind)](
    result: subprocess.CompletedProcess[str],
    failed: K,
    step: LifecycleStep,
) -> tuple[K, LifecycleFailure]:
    """
    Classify a failed udisksctl step into a reason and its facts.

    A polkit refusal (``--no-user-interaction`` with no rule) maps to
    ``NOT_AUTHORIZED`` so the operator is sent to ``hosts setup``; a
    missing daemon/binary maps to ``TOOL_NOT_AVAILABLE``; anything else is
    the stage-specific ``failed`` reason. Mount and umount steps are classified
    alike: both kinds of failure enum hold those two members.
    """
    failure = _command_failure(step, result)
    lowered = (failure.message or "").lower()
    kind = type(failed)
    # ty reads a member looked up through ``type[K]`` as ``str``; calling the
    # class on it gives the member back as ``K``.
    if any(sig in lowered for sig in _NOT_AUTHORIZED_SIGNATURES):
        return kind(kind.NOT_AUTHORIZED), failure
    elif any(sig in lowered for sig in _UDISKS_UNAVAILABLE_SIGNATURES):
        return kind(kind.TOOL_NOT_AVAILABLE), replace(failure, tool=_TOOL)
    elif _MODULE_MISSING_SIGNATURE in lowered:
        return kind(kind.TOOL_NOT_AVAILABLE), replace(failure, tool=_LVM_MODULE)
    else:
        return failed, failure


def _command_failure(
    step: LifecycleStep,
    result: subprocess.CompletedProcess[str],
) -> LifecycleFailure:
    return LifecycleFailure(
        step=step,
        exit_code=result.returncode,
        message=result.stderr.strip(),
    )


def _probe_failure(error: DeviceProbeError) -> LifecycleFailure:
    return LifecycleFailure(
        command=error.command,
        exit_code=error.returncode,
        message=error.stderr,
    )


def _connection_failure(
    volume: Volume,
    error: BaseException,
) -> tuple[bool, LifecycleFailure]:
    """``(tool_missing, failure)`` for an error caught as a connection failure."""
    match missing_local_tool(volume, error):
        case str() as tool:
            return True, LifecycleFailure(tool=_TOOL, command=tool)
        case None:
            return False, LifecycleFailure(message=describe_error(error))


def _redone_when_interrupted[R: (MountResult, UmountResult)](
    step: Callable[[], R],
    sleep: Callable[[float], None],
) -> R:
    """
    Run *step*, and run it again from the start when an ``udisksctl`` action is cut off.

    Either its connection drops mid-command, or udisksd exits before answering it.
    Both leave the action's outcome unknown: the unlock or the mount may have
    happened. The steps start by reading the device state, so a redo sees what the
    interrupted command did and does only what is left. Up to two redos, after 1 s
    then 3 s, as for an idempotent remote command (see
    :func:`remote.fabricssh.run_remote_command`). A host that cannot be reached at all
    is not redone: the probes have already retried it. Nor is a step that fails for
    any other reason. After the last attempt, its result or error is the step's.
    """
    return Retrying(
        stop=stop_after_attempt(3),
        wait=wait_chain(wait_fixed(1), wait_fixed(3)),
        retry=retry_if_exception(is_connection_lost) | retry_if_result(_udisksd_gone),
        retry_error_callback=_last_outcome,
        sleep=sleep,
    )(step)


def _udisksd_gone(result: MountResult | UmountResult) -> bool:
    """Tell whether *result* failed because udisksd exited during the call."""
    message = result.failure.message if result.failure is not None else None
    return message is not None and _UDISKSD_GONE_SIGNATURE in message.lower()


def _last_outcome(state: RetryCallState) -> object:
    """Return the last attempt's result, or raise its error."""
    assert state.outcome is not None  # noqa: S101 -- set once an attempt has run
    return state.outcome.result()


def mount_volume(
    volume: Volume,
    mount_config: UdisksMountConfig,
    resolved_endpoints: ResolvedEndpoints,
    passphrase_fn: CredentialFn,
    *,
    on_found: Callable[[FoundState], None] = lambda _: None,
    run: VolumeCommandRunner = run_on_volume,
    sleep: Callable[[float], None] = time.sleep,
) -> MountResult:
    """
    Mount a single volume via udisks. Idempotent: skips already mounted.

    *on_found* gets the state the volume is in, before anything is unlocked or
    mounted. A redone step calls it again, with what the interrupted one left: only
    the first call says how the volume was found.

    *sleep* paces the retries while udisks catches up with udev (see
    :func:`run_udisks`), and the redo of a step whose ``udisksctl`` action was cut
    off (see :func:`_redone_when_interrupted`).

    Connection failures (timeout, DNS, SSH errors) yield a failed
    ``MountResult`` with ``UNREACHABLE`` rather than crashing, and a failed
    device probe yields ``PROBE_FAILED``.  Anything else — a programming
    error — propagates.
    """
    answered = False

    def noting_answers(
        cmd: list[str],
        volume: Volume,
        resolved_endpoints: ResolvedEndpoints,
        *,
        idempotent: bool = False,
        stdin: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        nonlocal answered
        result = run(
            cmd,
            volume,
            resolved_endpoints,
            idempotent=idempotent,
            stdin=stdin,
        )
        answered = True
        return result

    try:
        return _redone_when_interrupted(
            partial(
                _mount_volume_inner,
                volume,
                mount_config,
                resolved_endpoints,
                passphrase_fn,
                on_found=on_found,
                run=noting_answers,
                sleep=sleep,
            ),
            sleep,
        )
    except DeviceProbeError as e:
        return MountResult(
            volume_slug=volume.slug,
            success=False,
            failure_reason=MountFailureKind.PROBE_FAILED,
            failure=_probe_failure(e),
            device_present=True,
        )
    except ssh_connection_errors() as e:
        tool_missing, failure = _connection_failure(volume, e)
        return MountResult(
            volume_slug=volume.slug,
            success=False,
            failure_reason=(
                MountFailureKind.TOOL_NOT_AVAILABLE
                if tool_missing
                else MountFailureKind.UNREACHABLE
            ),
            failure=failure,
            host_answered=answered or tool_missing,
        )


def _mount_volume_inner(
    volume: Volume,
    mount_config: UdisksMountConfig,
    resolved_endpoints: ResolvedEndpoints,
    passphrase_fn: CredentialFn,
    *,
    on_found: Callable[[FoundState], None],
    run: VolumeCommandRunner,
    sleep: Callable[[float], None],
) -> MountResult:
    """Core mount logic, separated for exception boundary in ``mount_volume``."""
    settle_udev(volume, resolved_endpoints, run=run)
    match mount_config.image:
        case None:
            return _mount_drive(
                volume,
                mount_config,
                container_device(mount_config),
                resolved_endpoints,
                passphrase_fn,
                on_found=on_found,
                run=run,
                sleep=sleep,
            )
        case image:
            attached = _ensure_attached(
                volume,
                mount_config,
                image,
                resolved_endpoints,
                on_found=on_found,
                run=run,
                sleep=sleep,
            )
            if isinstance(attached, MountResult):
                return attached
            result = _mount_drive(
                volume,
                mount_config,
                container_device(mount_config, attached.loops),
                resolved_endpoints,
                passphrase_fn,
                # Does not count when nbkp attached it, as the second call.
                on_found=lambda found: on_found(replace(found, attached=True)),
                run=run,
                sleep=sleep,
            )
            return replace(
                result,
                attached=True,
                image_loops=tuple(loop.path for loop in attached.loops),
            )


def _ensure_attached(
    volume: Volume,
    mount_config: UdisksMountConfig,
    image: str,
    resolved_endpoints: ResolvedEndpoints,
    *,
    on_found: Callable[[FoundState], None],
    run: VolumeCommandRunner,
    sleep: Callable[[float], None],
) -> ImageState | MountResult:
    """Attach *image* unless it is already, and return why it is not usable if so."""
    encrypted = mount_config.encryption is not None
    detached = MountResult(
        volume_slug=volume.slug,
        success=False,
        device_present=True,
        attached=False,
        unlocked=False if encrypted else None,
        mounted=False,
    )
    device = container_device(mount_config)
    state = read_image_state(
        volume,
        image,
        device,
        resolved_endpoints,
        signs=OwnershipSigns.of(volume, mount_config),
        run=run,
    )
    if state.kind is ImageStateKind.DETACHED:
        on_found(
            FoundState(unlocked=detached.unlocked, mounted=False, attached=False),
        )
        result = attach_image(volume, image, resolved_endpoints, run=run, sleep=sleep)
        if result.returncode != 0:
            reason, failure = _classify_udisks_failure(
                result,
                MountFailureKind.ATTACH_FAILED,
                LifecycleStep.ATTACH,
            )
            return replace(detached, failure_reason=reason, failure=failure)
        state = wait_for_image(
            lambda now: now.kind is ImageStateKind.ATTACHED,
            volume,
            image,
            device,
            resolved_endpoints,
            run=run,
            sleep=sleep,
        )
    match state.kind:
        case ImageStateKind.ATTACHED:
            return state
        case ImageStateKind.MISSING:
            return replace(
                detached,
                failure_reason=MountFailureKind.DEVICE_NOT_PRESENT,
                failure=LifecycleFailure(image=image, left_over=_left_open(state)),
                device_present=False,
            )
        case ImageStateKind.LEFT_OPEN:
            return replace(
                detached,
                failure_reason=MountFailureKind.IMAGE_LEFT_OPEN,
                failure=LifecycleFailure(image=image, left_over=_left_open(state)),
                attached=bool(state.loops),
            )
        case ImageStateKind.UNREADABLE:
            return MountResult(
                volume_slug=volume.slug,
                success=False,
                failure_reason=MountFailureKind.IMAGE_UNREADABLE,
                failure=LifecycleFailure(image=image, directory=state.unsearchable),
            )
        case ImageStateKind.DETACHED if device is None:
            return replace(
                detached,
                failure_reason=MountFailureKind.ATTACH_FAILED,
                # Attached, but no device found: no command failed.
                failure=LifecycleFailure(step=LifecycleStep.ATTACH),
            )
        case ImageStateKind.DETACHED | ImageStateKind.MISMATCHED:
            return replace(
                detached,
                failure_reason=MountFailureKind.IMAGE_MISMATCH,
                failure=LifecycleFailure(
                    image=image,
                    device_uuid=mount_config.device_uuid,
                    partition_uuid=mount_config.partition_uuid,
                    other_device=state.uuid_device,
                ),
                attached=bool(state.loops),
            )


def _left_open(state: ImageState) -> str | None:
    """Return the device that is, or else looks like, what is left of the image."""
    likely = (loop.device for loop in state.unclaimed)
    return next((loop.path for loop in (*state.left_over, *likely)), None)


def _mount_drive(
    volume: Volume,
    mount_config: UdisksMountConfig,
    device: VolumeDevice | None,
    resolved_endpoints: ResolvedEndpoints,
    passphrase_fn: CredentialFn,
    *,
    on_found: Callable[[FoundState], None],
    run: VolumeCommandRunner,
    sleep: Callable[[float], None],
) -> MountResult:
    """Unlock and mount *device*, if it is there."""
    present = device is not None and (
        detect_device_present(volume, device, resolved_endpoints, run=run)
        if mount_config.image is None
        else _wait_for_device(volume, device, resolved_endpoints, run=run, sleep=sleep)
    )
    if device is None or not present:
        return MountResult(
            volume_slug=volume.slug,
            success=False,
            failure_reason=MountFailureKind.DEVICE_NOT_PRESENT,
            failure=LifecycleFailure(
                device_uuid=mount_config.device_uuid,
                partition_uuid=mount_config.partition_uuid,
            ),
            device_present=False,
        )
    match _resolve_device_to_mount(
        volume,
        mount_config,
        device,
        resolved_endpoints,
        passphrase_fn,
        on_found=on_found,
        run=run,
        sleep=sleep,
    ):
        case MountResult() as failure:
            return failure
        case mountable:
            return _mount_device(
                volume,
                mountable,
                resolved_endpoints,
                encrypted=mount_config.encryption is not None,
                on_found=on_found,
                run=run,
                sleep=sleep,
            )


def _wait_for_device(
    volume: Volume,
    device: VolumeDevice,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner,
    sleep: Callable[[float], None],
) -> bool:
    """
    Return whether *device*, on an attached image, exists, or does within about 10 s.

    Its link was there when the state of the image was read, so a missing one is most
    likely being made again by udev. A drive is not waited for: it may be unplugged.
    """
    return read_until(
        partial(detect_device_present, volume, device, resolved_endpoints, run=run),
        bool,
        attempts=_UDISKS_RETRY_ATTEMPTS,
        delay_s=_UDISKS_RETRY_DELAY_S,
        sleep=sleep,
        before_again=lambda: settle_udev(volume, resolved_endpoints, run=run),
    )


def _resolve_device_to_mount(
    volume: Volume,
    mount_config: UdisksMountConfig,
    device: VolumeDevice,
    resolved_endpoints: ResolvedEndpoints,
    passphrase_fn: CredentialFn,
    *,
    on_found: Callable[[FoundState], None],
    run: VolumeCommandRunner,
    sleep: Callable[[float], None],
) -> MountableDevice | MountResult:
    """
    Return the block device to mount, unlocking *device* first when it is encrypted.

    Returns a failed ``MountResult`` when the device cannot be produced.
    """
    encryption = mount_config.encryption
    logical_volume = LogicalVolumeDevice.of(mount_config)
    opened = (
        find_cleartext_device(volume, encryption, device, resolved_endpoints, run=run)
        if encryption is not None
        else device
    )
    if logical_volume is not None:
        # Before unlocking: without the module, nothing could lock it again.
        enabled = run(build_enable_lvm_command(), volume, resolved_endpoints)
        if enabled.returncode != 0:
            return _activation_failure(
                volume.slug,
                enabled,
                unlocked=opened is not None if encryption is not None else None,
            )
    if encryption is not None and opened is None:
        on_found(FoundState(unlocked=False, mounted=False))
        opened = _unlock(
            volume,
            encryption,
            device,
            resolved_endpoints,
            passphrase_fn=passphrase_fn,
            run=run,
            sleep=sleep,
        )
    if isinstance(opened, MountResult):
        return opened
    partition = InnerPartition.of(mount_config)
    if partition is not None and isinstance(opened, CleartextDevice):
        return _open_partition(
            volume,
            opened,
            partition,
            resolved_endpoints,
            run=run,
            sleep=sleep,
        )
    return (
        _activate(
            volume,
            device,
            logical_volume,
            resolved_endpoints,
            encrypted=encryption is not None,
            run=run,
            sleep=sleep,
        )
        if logical_volume is not None
        else opened or device
    )


def _activation_failure(
    slug: VolumeSlug,
    result: subprocess.CompletedProcess[str],
    *,
    unlocked: bool | None,
) -> MountResult:
    reason, failure = _classify_udisks_failure(
        result,
        MountFailureKind.MOUNT_FAILED,
        LifecycleStep.ACTIVATE,
    )
    return MountResult(
        volume_slug=slug,
        success=False,
        failure_reason=reason,
        failure=failure,
        device_present=True,
        unlocked=unlocked,
        mounted=False,
    )


def _activate(
    volume: Volume,
    device: VolumeDevice,
    logical_volume: LogicalVolumeDevice,
    resolved_endpoints: ResolvedEndpoints,
    *,
    encrypted: bool,
    run: VolumeCommandRunner,
    sleep: Callable[[float], None],
) -> LogicalVolumeDevice | MountResult:
    """
    Return *logical_volume* once it is active in *device*, unlocked if *encrypted*.

    Most hosts activate it on their own soon after it appears. Asking for it as well
    waits for that, and covers the others.
    """
    container = read_lvm_container(volume, device, resolved_endpoints, run=run)
    if logical_volume in container.logical_volumes:
        return logical_volume
    result = run_udisks(
        build_activate_command(logical_volume),
        volume,
        resolved_endpoints,
        sleep=sleep,
        run=run,
    )
    settle_udev(volume, resolved_endpoints, run=run)
    container = read_lvm_container(volume, device, resolved_endpoints, run=run)
    if logical_volume in container.logical_volumes:
        return logical_volume
    unlocked = True if encrypted else None
    failed = _activation_failure(volume.slug, result, unlocked=unlocked)
    return (
        replace(
            failed,
            failure_reason=MountFailureKind.LOGICAL_VOLUME_NOT_FOUND,
            failure=LifecycleFailure(
                logical_volume=logical_volume.label,
                logical_volumes=tuple(lv.label for lv in container.logical_volumes),
            ),
        )
        if result.returncode == 0 or _NO_OBJECT_SIGNATURE in result.stderr.lower()
        else failed
    )


def _open_partition(
    volume: Volume,
    device: CleartextDevice,
    partition: InnerPartition,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner,
    sleep: Callable[[float], None],
) -> InnerPartition | MountResult:
    """Return *partition* once it has a device, which the unlocked *device* holds."""
    failed = MountResult(
        volume_slug=volume.slug,
        success=False,
        device_present=True,
        unlocked=True,
        mounted=False,
    )
    state = read_partitions(volume, device, partition, resolved_endpoints, run=run)
    if state.kind is ImageStateKind.DETACHED:
        result = retry_udisks(
            partial(attach_partitions, volume, device, resolved_endpoints, run=run),
            volume,
            resolved_endpoints,
            sleep=sleep,
            run=run,
        )
        if result.returncode != 0:
            reason, failure = _classify_udisks_failure(
                result,
                MountFailureKind.MOUNT_FAILED,
                LifecycleStep.ATTACH,
            )
            return replace(
                failed,
                failure_reason=(
                    MountFailureKind.TOOL_NOT_AVAILABLE
                    if result.returncode == _NOT_FOUND_STATUS
                    else reason
                ),
                failure=(
                    replace(failure, tool=PYTHON)
                    if result.returncode == _NOT_FOUND_STATUS
                    else failure
                ),
            )
        state = read_partitions(volume, device, partition, resolved_endpoints, run=run)
    # Also when an interrupted attempt attached it and got no further.
    if state.kind is not ImageStateKind.ATTACHED and needs_rescan(
        read_sector_size(volume, device, resolved_endpoints, run=run),
    ):
        for loop in state.loops:
            run_udisks(
                build_rescan_command(loop),
                volume,
                resolved_endpoints,
                sleep=sleep,
                run=run,
            )
    if state.kind is not ImageStateKind.ATTACHED and state.uuid_device is None:
        state = wait_for_image(
            lambda now: now.kind is ImageStateKind.ATTACHED,
            volume,
            device.path,
            partition.device,
            resolved_endpoints,
            run=run,
            sleep=sleep,
        )
    return (
        partition
        if state.kind is ImageStateKind.ATTACHED
        else replace(
            failed,
            failure_reason=MountFailureKind.PARTITION_NOT_FOUND,
            failure=LifecycleFailure(
                volume_uuid=partition.uuid,
                other_device=state.uuid_device,
            ),
        )
    )


def _unlock_failure(
    slug: VolumeSlug,
    reason: MountFailureKind,
    failure: LifecycleFailure,
) -> MountResult:
    """Failed ``MountResult`` for the unlock stage (device is present)."""
    return MountResult(
        volume_slug=slug,
        success=False,
        failure_reason=reason,
        failure=failure,
        device_present=True,
        unlocked=False,
    )


def _unlock(
    volume: Volume,
    encryption: EncryptionConfig,
    device: VolumeDevice,
    resolved_endpoints: ResolvedEndpoints,
    *,
    passphrase_fn: CredentialFn,
    run: VolumeCommandRunner,
    sleep: Callable[[float], None],
) -> CleartextDevice | MountResult:
    """
    Unlock the encrypted *device* and return its cleartext device.

    A passphrase that cannot be retrieved is reported as
    ``PASSPHRASE_NOT_AVAILABLE`` for a drive that *is* plugged in — the case
    prefetching deliberately leaves to this step (see
    :func:`credentials.prefetch_credentials`).
    """
    passphrase_id = encryption.passphrase_id
    try:
        passphrase = passphrase_fn(passphrase_id)
    except CredentialError as e:
        return _unlock_failure(
            volume.slug,
            MountFailureKind.PASSPHRASE_NOT_AVAILABLE,
            LifecycleFailure(passphrase_id=passphrase_id, credential_error=e),
        )
    result = retry_udisks(
        _unlock_attempt(
            volume,
            encryption,
            device,
            passphrase,
            resolved_endpoints,
            run=run,
        ),
        volume,
        resolved_endpoints,
        sleep=sleep,
        run=run,
    )
    if result.returncode != 0:
        reason, failure = _classify_udisks_failure(
            result,
            MountFailureKind.UNLOCK_FAILED,
            LifecycleStep.UNLOCK,
        )
        return _unlock_failure(volume.slug, reason, failure)
    # Prefer the device udisks reports on stdout ("Unlocked X as /dev/dm-N");
    # re-probing with lsblk here races the cleartext device's sysfs entry
    # appearing asynchronously after unlock.
    cleartext = parse_unlocked_device(result.stdout) or find_cleartext_device(
        volume,
        encryption,
        device,
        resolved_endpoints,
        run=run,
    )
    return (
        cleartext
        if cleartext is not None
        else _unlock_failure(
            volume.slug,
            MountFailureKind.UNLOCK_FAILED,
            # Unlocked, but no cleartext device found: no command failed.
            LifecycleFailure(step=LifecycleStep.UNLOCK),
        )
    )


def _unlock_attempt(
    volume: Volume,
    encryption: EncryptionConfig,
    device: VolumeDevice,
    passphrase: SecretStr,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner,
) -> Callable[[], subprocess.CompletedProcess[str]]:
    """Return what asks udisks to unlock *device*, once per call."""
    match encryption:
        case LuksEncryptionConfig():
            return partial(
                run,
                build_unlock_command(device),
                volume,
                resolved_endpoints,
                stdin=passphrase.get_secret_value(),
            )
        case VeraCryptEncryptionConfig(pim=pim):
            return partial(
                unlock_veracrypt,
                device,
                passphrase,
                pim,
                volume,
                resolved_endpoints,
                run=run,
            )


def _mount_device(
    volume: Volume,
    device: MountableDevice,
    resolved_endpoints: ResolvedEndpoints,
    *,
    encrypted: bool,
    on_found: Callable[[FoundState], None],
    run: VolumeCommandRunner,
    sleep: Callable[[float], None],
) -> MountResult:
    present = MountResult(
        volume_slug=volume.slug,
        success=True,
        device_present=True,
        unlocked=True if encrypted else None,
        cleartext_device=device.path if encrypted else None,
    )
    existing = find_mountpoint(volume, device, resolved_endpoints, run=run)
    # After an unlock, this is the second call, which does not count.
    on_found(FoundState(unlocked=present.unlocked, mounted=existing is not None))
    if existing is not None:
        return replace(present, mounted=True, effective_path=existing)
    result = run_udisks(
        build_mount_command(device),
        volume,
        resolved_endpoints,
        sleep=sleep,
        run=run,
    )
    if result.returncode != 0:
        reason, failure = _classify_udisks_failure(
            result,
            MountFailureKind.MOUNT_FAILED,
            LifecycleStep.MOUNT,
        )
        return replace(
            present,
            success=False,
            failure_reason=reason,
            failure=failure,
            mounted=False,
        )
    else:
        return replace(
            present,
            mounted=True,
            effective_path=find_mountpoint(volume, device, resolved_endpoints, run=run),
        )


def umount_volume(
    volume: Volume,
    mount_config: UdisksMountConfig,
    resolved_endpoints: ResolvedEndpoints,
    *,
    goal: UmountGoal = UMOUNT_AND_LOCK,
    run: VolumeCommandRunner = run_on_volume,
    sleep: Callable[[float], None] = time.sleep,
) -> UmountResult:
    """
    Umount, lock and detach the disk image of a volume, as far as *goal* asks.

    A goal with nothing to undo does not contact the host.
    *sleep* paces the retries while udisks catches up with udev (see
    :func:`run_udisks`), and the redo of a step whose ``udisksctl`` action was cut
    off (see :func:`_redone_when_interrupted`).
    Connection failures and failed device probes yield a failed
    ``UmountResult`` rather than crashing; programming errors propagate.
    """
    if not (goal.unmount or goal.lock or goal.detach):
        return UmountResult(volume_slug=volume.slug, success=True, kept=goal.kept)
    try:
        return _redone_when_interrupted(
            partial(
                _umount_volume_inner,
                volume,
                mount_config,
                resolved_endpoints,
                goal=goal,
                run=run,
                sleep=sleep,
            ),
            sleep,
        )
    except DeviceProbeError as e:
        return UmountResult(
            volume_slug=volume.slug,
            success=False,
            failure_reason=UmountFailureKind.PROBE_FAILED,
            failure=_probe_failure(e),
        )
    except ssh_connection_errors() as e:
        tool_missing, failure = _connection_failure(volume, e)
        return UmountResult(
            volume_slug=volume.slug,
            success=False,
            failure_reason=(
                UmountFailureKind.TOOL_NOT_AVAILABLE
                if tool_missing
                else UmountFailureKind.UNREACHABLE
            ),
            failure=failure,
        )


def _umount_volume_inner(
    volume: Volume,
    mount_config: UdisksMountConfig,
    resolved_endpoints: ResolvedEndpoints,
    *,
    goal: UmountGoal,
    run: VolumeCommandRunner,
    sleep: Callable[[float], None],
) -> UmountResult:
    """Core umount logic, separated for exception boundary in ``umount_volume``."""
    done = UmountResult(volume_slug=volume.slug, success=True, kept=goal.kept)
    match mount_config.image:
        case None:
            failed = _umount_drive(
                volume,
                mount_config,
                container_device(mount_config),
                resolved_endpoints,
                goal=goal,
                run=run,
                sleep=sleep,
            )
            return failed or done
        case image:
            known = tuple(LoopDevice(path) for path in goal.image_loops)
            signs = OwnershipSigns.of(volume, mount_config, known)
            state = read_image_state(
                volume,
                image,
                container_device(mount_config),
                resolved_endpoints,
                signs=signs,
                run=run,
            )
            if goal.detach and state.unclaimed and not state.open_loops:
                return _left_alone(volume.slug, image, state.unclaimed[0])
            # Otherwise the UUID is another device's, which is not nbkp's to unmount.
            failed = (
                _umount_drive(
                    volume,
                    mount_config,
                    container_device(mount_config, state.open_loops),
                    resolved_endpoints,
                    goal=goal,
                    run=run,
                    sleep=sleep,
                )
                if state.is_open
                else None
            )
            return failed or (
                _detach_unless_in_use(
                    volume,
                    mount_config,
                    image,
                    resolved_endpoints,
                    # Closing it takes the other signs away.
                    signs=replace(signs, loops=(*known, *state.open_loops)),
                    run=run,
                    sleep=sleep,
                )
                if goal.detach and state.open_loops
                else done
            )


def _left_alone(slug: VolumeSlug, image: str, loop: OpenLoop) -> UmountResult:
    """Return the failure that names *loop*, which nothing tells is the volume's."""
    return UmountResult(
        volume_slug=slug,
        success=False,
        failure_reason=UmountFailureKind.IMAGE_LEFT_OPEN,
        failure=LifecycleFailure(
            image=image,
            left_over=loop.device.path,
            closing_commands=tuple(map(shlex.join, loop.closing_commands)),
        ),
    )


def _detach_unless_in_use(
    volume: Volume,
    mount_config: UdisksMountConfig,
    image: str,
    resolved_endpoints: ResolvedEndpoints,
    *,
    signs: OwnershipSigns,
    run: VolumeCommandRunner,
    sleep: Callable[[float], None],
) -> UmountResult:
    """Detach *image*, unless another volume in it is mounted or unlocked."""
    state = read_image_state(
        volume,
        image,
        container_device(mount_config),
        resolved_endpoints,
        signs=signs,
        run=run,
    )
    done = UmountResult(volume_slug=volume.slug, success=True)
    if state.in_use:
        return replace(done, kept=KeepReason.IMAGE_IN_USE)
    detach = partial(
        _detach,
        volume,
        image,
        container_device(mount_config),
        state,
        resolved_endpoints,
        signs=signs,
        run=run,
        sleep=sleep,
    )
    failed = detach()
    logical_volume = LogicalVolumeDevice.of(mount_config)
    if failed is None or logical_volume is None or mount_config.encryption is not None:
        return failed or done
    # See `_close_lvm`: its logical volumes can have been activated since.
    device = container_device(mount_config, state.open_loops)
    container = (
        read_lvm_container(volume, device, resolved_endpoints, run=run)
        if device is not None
        else None
    )
    if device is None or container is None or not container.logical_volumes:
        return failed
    return (
        _close_lvm(
            volume,
            device,
            logical_volume,
            container,
            resolved_endpoints,
            encrypted=False,
            run=run,
            sleep=sleep,
        )
        or detach()
        or done
    )


def _detach(
    volume: Volume,
    image: str,
    device: VolumeDevice | None,
    state: ImageState,
    resolved_endpoints: ResolvedEndpoints,
    *,
    signs: OwnershipSigns,
    run: VolumeCommandRunner,
    sleep: Callable[[float], None],
) -> UmountResult | None:
    """
    Detach *image*, which holds *device*, and return why it is still attached.

    The state decides, not the commands: one succeeds on a device in use, which stays
    attached, and fails on a device detached meanwhile.
    """
    results = [
        run(build_detach_command(loop), volume, resolved_endpoints)
        for loop in state.open_loops
    ]
    refused = next((r for r in results if r.returncode != 0), None)
    left = wait_for_image(
        # A refusal is final: only a device that is being released is worth a wait.
        lambda now: not now.open_loops or refused is not None,
        volume,
        image,
        device,
        resolved_endpoints,
        signs=signs,
        run=run,
        sleep=sleep,
    )
    if not left.open_loops:
        return None
    reason, failure = (
        _classify_udisks_failure(
            refused,
            UmountFailureKind.DETACH_FAILED,
            LifecycleStep.DETACH,
        )
        if refused is not None
        else (
            UmountFailureKind.DETACH_FAILED,
            LifecycleFailure(step=LifecycleStep.DETACH, image=image),
        )
    )
    return UmountResult(
        volume_slug=volume.slug,
        success=False,
        failure_reason=reason,
        failure=failure,
    )


def _umount_drive(
    volume: Volume,
    mount_config: UdisksMountConfig,
    device: VolumeDevice | None,
    resolved_endpoints: ResolvedEndpoints,
    *,
    goal: UmountGoal,
    run: VolumeCommandRunner,
    sleep: Callable[[float], None],
) -> UmountResult | None:
    """
    Umount and lock *device*.

    Returns the step that failed or why it stays unlocked, ``None`` when it is done.
    """
    slug = volume.slug
    if device is None:
        return None
    logical_volume = LogicalVolumeDevice.of(mount_config)
    container = (
        read_lvm_container(volume, device, resolved_endpoints, run=run)
        if logical_volume is not None
        else None
    )
    mounted = device_to_mount(volume, mount_config, device, resolved_endpoints, run=run)
    mount = (
        find_mount(volume, mounted, resolved_endpoints, run=run)
        if mounted is not None
        else None
    )
    if goal.unmount and mount is not None:
        result = run_udisks(
            build_unmount_command(mount.device),
            volume,
            resolved_endpoints,
            sleep=sleep,
            run=run,
        )
        if result.returncode != 0:
            reason, failure = _classify_udisks_failure(
                result,
                UmountFailureKind.UNMOUNT_FAILED,
                LifecycleStep.UMOUNT,
            )
            return UmountResult(
                volume_slug=slug,
                success=False,
                failure_reason=reason,
                failure=failure,
            )

    if logical_volume is not None and container is not None:
        encrypted = mount_config.encryption is not None
        # Without encryption, it is the disk image that they keep open.
        if not (goal.lock if encrypted else goal.detach):
            return None
        close = partial(
            _close_lvm,
            volume,
            device,
            logical_volume,
            resolved_endpoints=resolved_endpoints,
            encrypted=encrypted,
            run=run,
            sleep=sleep,
        )
        closed = close(container)
        if closed is None or closed.failure_reason is not UmountFailureKind.LOCK_FAILED:
            return closed
        now = read_lvm_container(volume, device, resolved_endpoints, run=run)
        return close(now) if now.logical_volumes else closed
    partition = InnerPartition.of(mount_config)
    if goal.lock and partition is not None and mount_config.encryption is not None:
        return _lock_partitions(
            volume,
            mount_config.encryption,
            device,
            partition,
            resolved_endpoints,
            run=run,
            sleep=sleep,
        )
    # For an encrypted volume, that device is the cleartext mapper, which only
    # exists while the container is unlocked.
    if goal.lock and mount_config.encryption is not None and mounted is not None:
        return _lock(volume, device, resolved_endpoints, run=run, sleep=sleep)
    return None


def _lock(
    volume: Volume,
    device: VolumeDevice,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner,
    sleep: Callable[[float], None],
) -> UmountResult | None:
    """Lock *device*, and return why it is still unlocked."""
    result = run_udisks(
        build_lock_command(device),
        volume,
        resolved_endpoints,
        sleep=sleep,
        run=run,
    )
    if result.returncode == 0:
        return None
    # A failure, not a warning: the volume is left unlocked, which is what the
    # lifecycle exists to prevent.
    reason, failure = _classify_udisks_failure(
        result,
        UmountFailureKind.LOCK_FAILED,
        LifecycleStep.LOCK,
    )
    return UmountResult(
        volume_slug=volume.slug,
        success=False,
        failure_reason=reason,
        failure=failure,
    )


def _lock_partitions(
    volume: Volume,
    encryption: EncryptionConfig,
    device: VolumeDevice,
    partition: InnerPartition,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner,
    sleep: Callable[[float], None],
) -> UmountResult | None:
    """
    Lock *device* unless another partition in it is mounted.

    The loop device that shows its partitions keeps it open, and is detached first.
    """
    cleartext = find_cleartext_device(
        volume,
        encryption,
        device,
        resolved_endpoints,
        run=run,
    )
    if cleartext is None:
        return None
    state = read_partitions(volume, cleartext, partition, resolved_endpoints, run=run)
    if state.in_use:
        return UmountResult(
            volume_slug=volume.slug,
            success=True,
            kept=KeepReason.CONTAINER_IN_USE,
        )
    still_attached = (
        _detach(
            volume,
            cleartext.path,
            partition.device,
            state,
            resolved_endpoints,
            signs=OwnershipSigns(),
            run=run,
            sleep=sleep,
        )
        if state.loops
        else None
    )
    return still_attached or _lock(
        volume,
        device,
        resolved_endpoints,
        run=run,
        sleep=sleep,
    )


def _close_lvm(
    volume: Volume,
    device: VolumeDevice,
    logical_volume: LogicalVolumeDevice,
    container: LvmContainer,
    resolved_endpoints: ResolvedEndpoints,
    *,
    encrypted: bool,
    run: VolumeCommandRunner,
    sleep: Callable[[float], None],
) -> UmountResult | None:
    """
    Release *device* unless another volume in it is mounted, and lock it if *encrypted*.

    Its logical volumes keep it open, all of them, whoever activated them: each is
    deactivated first. *container* is the state before *logical_volume* was unmounted.

    The host activates what it finds in a new device by itself, and can do so after they
    were deactivated here. The caller then does this again.
    """
    if encrypted and not container.unlocked:
        return None
    if container.in_use_besides(logical_volume):
        # Without encryption, it is the disk image that stays attached.
        kept = KeepReason.CONTAINER_IN_USE if encrypted else KeepReason.IMAGE_IN_USE
        return UmountResult(volume_slug=volume.slug, success=True, kept=kept)
    act = partial(
        run_udisks,
        volume=volume,
        resolved_endpoints=resolved_endpoints,
        sleep=sleep,
        run=run,
    )
    # A thin volume before its pool.
    active = reversed(container.logical_volumes)
    deactivated = [
        act(command)
        for command in (
            build_enable_lvm_command(),
            *(build_deactivate_command(lv) for lv in active),
        )
    ]
    refused = next((r for r in deactivated if r.returncode != 0), None)
    locked = act(build_lock_command(device)) if encrypted else None
    # Locking a device that is still in use only says that it is busy.
    failed = refused or locked
    if failed is None or (locked is not None and locked.returncode == 0):
        return None
    reason, failure = _classify_udisks_failure(
        failed,
        UmountFailureKind.LOCK_FAILED if encrypted else UmountFailureKind.DETACH_FAILED,
        LifecycleStep.DEACTIVATE if refused is not None else LifecycleStep.LOCK,
    )
    return UmountResult(
        volume_slug=volume.slug,
        success=False,
        failure_reason=reason,
        failure=failure,
    )
