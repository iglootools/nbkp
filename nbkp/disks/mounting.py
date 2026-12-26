"""
Mount and unmount one volume through udisks2 (``udisksctl``).

Mounting finds the device, unlocks a LUKS container and mounts the filesystem;
unmounting umounts it and locks the container again. Around them: the retries
while udisks catches up with udev, how a failed step is classified, and the
results. :mod:`.udisks` builds the commands, :mod:`.detection` reads the device
state, and :mod:`.session` runs these steps around a command.
"""

import subprocess
import time
from collections.abc import Callable, Collection
from dataclasses import replace
from functools import partial
from types import MappingProxyType
from typing import cast

from tenacity import (
    RetryCallState,
    Retrying,
    retry_if_exception,
    retry_if_result,
    stop_after_attempt,
    wait_chain,
    wait_fixed,
)

from nbkp.config import Config, MountConfig, Volume
from nbkp.credentials import CredentialError, CredentialFn
from nbkp.disks.detection import (
    DeviceProbeError,
    detect_device_present,
    discover_cleartext_device,
    find_mount,
    find_mountpoint,
    resolve_target_device,
    settle_udev,
)
from nbkp.disks.restore import (
    UMOUNT_AND_LOCK,
    FoundState,
    UmountGoal,
    UmountGoals,
)
from nbkp.disks.results import (
    LifecycleFailure,
    LifecycleStep,
    MountFailureKind,
    MountResult,
    UmountFailureKind,
    UmountResult,
    missing_local_tool,
)
from nbkp.disks.selection import lifecycle_volumes
from nbkp.disks.udisks import (
    build_lock_command,
    build_mount_command,
    build_unlock_command,
    build_unmount_command,
    parse_unlocked_device,
)
from nbkp.remote.dispatch import VolumeCommandRunner, run_on_volume
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.remote.errors import (
    describe_error,
    is_connection_lost,
    ssh_connection_errors,
)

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
# not have probed it ("no such interface", "is not a mountable filesystem"). Also
# covers slow or loaded remote hosts where udev lags. A wrong passphrase or a
# refused authorization matches none of these, so it is reported at once.
#
# "file exists" is an unlock that found the mapping a pulled-out drive left behind.
# The failed unlock makes udisks remove it, so the next attempt works.
# See "A pulled-out encrypted drive" in docs/internals.md.
_TRANSIENT_UDISKS_SIGNATURES = (
    "is not a mountable filesystem",
    "looking up object",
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
    """
    Run a ``udisksctl`` command, retrying while udisks catches up with udev.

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
    )(partial(run, command, volume, resolved_endpoints, stdin=stdin))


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
    ``NOT_AUTHORIZED`` so the operator is sent to ``disks setup-auth``; a
    missing daemon/binary maps to ``UDISKS_NOT_AVAILABLE``; anything else is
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
        return kind(kind.UDISKS_NOT_AVAILABLE), failure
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
            return True, LifecycleFailure(command=tool)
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
    mount_config: MountConfig,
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
                MountFailureKind.UDISKS_NOT_AVAILABLE
                if tool_missing
                else MountFailureKind.UNREACHABLE
            ),
            failure=failure,
            host_answered=answered or tool_missing,
        )


def _mount_volume_inner(
    volume: Volume,
    mount_config: MountConfig,
    resolved_endpoints: ResolvedEndpoints,
    passphrase_fn: CredentialFn,
    *,
    on_found: Callable[[FoundState], None],
    run: VolumeCommandRunner,
    sleep: Callable[[float], None],
) -> MountResult:
    """Core mount logic, separated for exception boundary in ``mount_volume``."""
    settle_udev(volume, resolved_endpoints, run=run)
    if not detect_device_present(
        volume,
        mount_config.device_uuid,
        resolved_endpoints,
        run=run,
    ):
        return MountResult(
            volume_slug=volume.slug,
            success=False,
            failure_reason=MountFailureKind.DEVICE_NOT_PRESENT,
            failure=LifecycleFailure(device_uuid=mount_config.device_uuid),
            device_present=False,
        )
    match _resolve_device_to_mount(
        volume,
        mount_config,
        resolved_endpoints,
        passphrase_fn,
        on_found=on_found,
        run=run,
        sleep=sleep,
    ):
        case MountResult() as failure:
            return failure
        case str() as device:
            return _mount_device(
                volume,
                mount_config,
                device,
                resolved_endpoints,
                on_found=on_found,
                run=run,
                sleep=sleep,
            )


def _resolve_device_to_mount(
    volume: Volume,
    mount_config: MountConfig,
    resolved_endpoints: ResolvedEndpoints,
    passphrase_fn: CredentialFn,
    *,
    on_found: Callable[[FoundState], None],
    run: VolumeCommandRunner,
    sleep: Callable[[float], None],
) -> str | MountResult:
    """
    Return the block device to mount, unlocking the LUKS container first if needed.

    Returns a failed ``MountResult`` when the device cannot be produced.
    """
    match mount_config.encryption:
        case None:
            return f"/dev/disk/by-uuid/{mount_config.device_uuid}"
        case encryption:
            existing = discover_cleartext_device(
                volume,
                mount_config.device_uuid,
                resolved_endpoints,
                run=run,
            )
            if existing is not None:
                return existing
            on_found(FoundState(unlocked=False, mounted=False))
            return _unlock(
                volume,
                mount_config.device_uuid,
                encryption.passphrase_id,
                resolved_endpoints,
                passphrase_fn,
                run=run,
                sleep=sleep,
            )


def _unlock_failure(
    slug: str,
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
        luks_unlocked=False,
    )


def _unlock(
    volume: Volume,
    device_uuid: str,
    passphrase_id: str,
    resolved_endpoints: ResolvedEndpoints,
    passphrase_fn: CredentialFn,
    *,
    run: VolumeCommandRunner,
    sleep: Callable[[float], None],
) -> str | MountResult:
    """
    Unlock a LUKS container and return its cleartext device.

    A passphrase that cannot be retrieved is reported as
    ``PASSPHRASE_NOT_AVAILABLE`` for a drive that *is* plugged in — the case
    prefetching deliberately leaves to this step (see
    :func:`credentials.prefetch_credentials`).
    """
    try:
        passphrase = passphrase_fn(passphrase_id)
    except CredentialError as e:
        return _unlock_failure(
            volume.slug,
            MountFailureKind.PASSPHRASE_NOT_AVAILABLE,
            LifecycleFailure(passphrase_id=passphrase_id, credential_error=e),
        )
    result = run_udisks(
        build_unlock_command(device_uuid),
        volume,
        resolved_endpoints,
        stdin=passphrase,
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
    device = parse_unlocked_device(result.stdout) or discover_cleartext_device(
        volume,
        device_uuid,
        resolved_endpoints,
        run=run,
    )
    return (
        device
        if device is not None
        else _unlock_failure(
            volume.slug,
            MountFailureKind.UNLOCK_FAILED,
            # Unlocked, but no cleartext device found: no command failed.
            LifecycleFailure(step=LifecycleStep.UNLOCK),
        )
    )


def _mount_device(
    volume: Volume,
    mount_config: MountConfig,
    device: str,
    resolved_endpoints: ResolvedEndpoints,
    *,
    on_found: Callable[[FoundState], None],
    run: VolumeCommandRunner,
    sleep: Callable[[float], None],
) -> MountResult:
    encrypted = mount_config.encryption is not None
    present = MountResult(
        volume_slug=volume.slug,
        success=True,
        device_present=True,
        luks_unlocked=True if encrypted else None,
        cleartext_device=device if encrypted else None,
    )
    existing = find_mountpoint(volume, device, resolved_endpoints, run=run)
    # After an unlock, this is the second call, which does not count.
    on_found(FoundState(unlocked=True, mounted=existing is not None))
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
    mount_config: MountConfig,
    resolved_endpoints: ResolvedEndpoints,
    *,
    goal: UmountGoal = UMOUNT_AND_LOCK,
    run: VolumeCommandRunner = run_on_volume,
    sleep: Callable[[float], None] = time.sleep,
) -> UmountResult:
    """
    Umount and lock LUKS for a single volume, as far as *goal* asks.

    A goal with nothing to undo does not contact the host.
    *sleep* paces the retries while udisks catches up with udev (see
    :func:`run_udisks`), and the redo of a step whose ``udisksctl`` action was cut
    off (see :func:`_redone_when_interrupted`).
    Connection failures and failed device probes yield a failed
    ``UmountResult`` rather than crashing; programming errors propagate.
    """
    if not (goal.unmount or goal.lock):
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
                UmountFailureKind.UDISKS_NOT_AVAILABLE
                if tool_missing
                else UmountFailureKind.UNREACHABLE
            ),
            failure=failure,
        )


def _umount_volume_inner(
    volume: Volume,
    mount_config: MountConfig,
    resolved_endpoints: ResolvedEndpoints,
    *,
    goal: UmountGoal,
    run: VolumeCommandRunner,
    sleep: Callable[[float], None],
) -> UmountResult:
    """Core umount logic, separated for exception boundary in ``umount_volume``."""
    slug = volume.slug

    device = resolve_target_device(volume, mount_config, resolved_endpoints, run=run)

    mount = (
        find_mount(volume, device, resolved_endpoints, run=run)
        if device is not None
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

    # For an encrypted volume, a resolved device is the cleartext mapper, which
    # only exists while the container is unlocked.
    if goal.lock and mount_config.encryption is not None and device is not None:
        result = run_udisks(
            build_lock_command(mount_config.device_uuid),
            volume,
            resolved_endpoints,
            sleep=sleep,
            run=run,
        )
        if result.returncode != 0:
            # A failure, not a warning: the volume is left unlocked, which is
            # what the lifecycle exists to prevent.
            reason, failure = _classify_udisks_failure(
                result,
                UmountFailureKind.LOCK_FAILED,
                LifecycleStep.LOCK,
            )
            return UmountResult(
                volume_slug=slug,
                success=False,
                failure_reason=reason,
                failure=failure,
            )

    return UmountResult(volume_slug=slug, success=True, kept=goal.kept)


def mount_volumes(
    config: Config,
    resolved_endpoints: ResolvedEndpoints,
    passphrase_fn: CredentialFn,
    *,
    names: list[str] | None = None,
    on_found: Callable[[str, FoundState], None] | None = None,
    on_mount_start: Callable[[str], None] | None = None,
    on_mount_end: Callable[[str, MountResult], None] | None = None,
    run: VolumeCommandRunner = run_on_volume,
) -> list[MountResult]:
    """
    Mount all volumes with mount config. Idempotent: skips already mounted.

    *on_found* gets each volume's state as :func:`mount_volume` reports it.
    """

    def _mount_one(slug: str, vol: Volume, mount_cfg: MountConfig) -> MountResult:
        if on_mount_start is not None:
            on_mount_start(slug)
        result = mount_volume(
            volume=vol,
            mount_config=mount_cfg,
            resolved_endpoints=resolved_endpoints,
            passphrase_fn=passphrase_fn,
            on_found=(
                partial(on_found, slug) if on_found is not None else lambda _: None
            ),
            run=run,
        )
        if on_mount_end is not None:
            on_mount_end(slug, result)
        return result

    return [
        _mount_one(slug, vol, mount_cfg)
        for slug, vol, mount_cfg in lifecycle_volumes(config, resolved_endpoints, names)
    ]


def umount_volumes(
    config: Config,
    resolved_endpoints: ResolvedEndpoints,
    *,
    names: list[str] | None = None,
    goals: UmountGoals = MappingProxyType({}),
    unreached: Collection[str] = (),
    on_umount_start: Callable[[str], None] | None = None,
    on_umount_end: Callable[[str, UmountResult], None] | None = None,
    run: VolumeCommandRunner = run_on_volume,
) -> list[UmountResult]:
    """
    Umount and lock LUKS for all volumes with mount config.

    *goals* says what to undo on each volume (see :func:`disks.restore.plan_umount`).
    One it does not name is unmounted and locked, whoever mounted it.  Umounts in
    reverse order.

    *unreached* are the volumes whose host never answered while mounting. Asking it
    again would only wait for the same timeout, so they are reported as
    ``NOT_ATTEMPTED``.
    """

    def _umount_one(slug: str, vol: Volume, mount_cfg: MountConfig) -> UmountResult:
        if on_umount_start is not None:
            on_umount_start(slug)
        result = (
            UmountResult(
                volume_slug=slug,
                success=False,
                failure_reason=UmountFailureKind.NOT_ATTEMPTED,
                failure=LifecycleFailure(),
            )
            if slug in unreached
            else umount_volume(
                volume=vol,
                mount_config=mount_cfg,
                resolved_endpoints=resolved_endpoints,
                goal=goals.get(slug, UMOUNT_AND_LOCK),
                run=run,
            )
        )
        if on_umount_end is not None:
            on_umount_end(slug, result)
        return result

    return [
        _umount_one(slug, vol, mount_cfg)
        for slug, vol, mount_cfg in lifecycle_volumes(
            config,
            resolved_endpoints,
            names,
            mounting=False,
        )
    ]
