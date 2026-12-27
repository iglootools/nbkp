"""
Mounting on macOS, with ``diskutil``: what the engines that use it share.

An engine says how to find, open and close its kind of volume
(:class:`MacosTarget`), and :class:`MacosEngine` does the rest. Opening is what comes
before mounting: attaching an image, unlocking an encrypted volume, or one after the
other. The volumes are those of the Mac nbkp runs on: the config accepts these engines
for local volumes only.

Nothing here can wait for a person. A command that needs a passphrase is given it on
stdin, since macOS asks for it in a dialog otherwise, and every command is stopped
when it takes too long.
See "macOS never asks for a passphrase" in docs/internals.md.
"""

import os
import plistlib
import shutil
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import PurePath
from typing import Any, Protocol
from xml.parsers.expat import ExpatError

from tenacity import Retrying, retry_if_result, stop_after_attempt, wait_fixed

from nbkp.config import Volume
from nbkp.credentials import CredentialError, CredentialFn
from nbkp.mountengine.capabilities import MountCapabilities, MountToolCapabilities
from nbkp.mountengine.errors import DeviceProbeError
from nbkp.mountengine.observation import MountObservation
from nbkp.mountengine.restore import FoundState, KeepReason, UmountGoal
from nbkp.mountengine.results import (
    LifecycleFailure,
    LifecycleStep,
    MountFailureKind,
    MountResult,
    UmountFailureKind,
    UmountResult,
)
from nbkp.remote.dispatch import (
    VolumeCommandRunner,
    WhichFn,
    check_command_available,
    run_on_volume,
)
from nbkp.remote.endpoints import ResolvedEndpoints

OLDEST_SUPPORTED_MACOS = 26
"""The first macOS whose ``diskutil`` attaches disk images."""

# Long enough for macOS to check a filesystem that was not unmounted cleanly, which it
# does before mounting it.
_CHANGE_TIMEOUT_S = 300
_PROBE_TIMEOUT_S = 30

# Not `timeout`, which macOS does not ship. The watcher drops its output, so that the
# sleep it leaves behind does not hold the pipes nbkp reads to the end. A job in the
# background reads nothing by default, hence stdin through another descriptor.
_LIMITED_SCRIPT = (
    'limit=$1; shift; exec 3<&0; "$@" <&3 & command=$!; '
    '{ sleep "$limit"; kill -TERM "$command"; sleep 5; kill -KILL "$command"; } '
    "3<&- </dev/null >/dev/null 2>&1 & watcher=$!; "
    'wait "$command"; code=$?; kill "$watcher" 2>/dev/null; exit "$code"'
)

# How a shell reports a command ended by SIGTERM or SIGKILL.
_STOPPED = frozenset({128 + 15, 128 + 9})
_COMMAND_NOT_FOUND = 127

# Spotlight and the like open files on a volume that was just written to, and let go
# of it a moment later. Something the user left open does not go away, and is reported.
_BUSY_SIGNATURES = (
    "busy",
    "in use",
    "dissent",
    "couldn't be unmounted",
)
_BUSY_ATTEMPTS = 5
_BUSY_DELAY_S = 2.0

# While macOS attaches many images, what it says of one can lag behind what it did.
_MOUNTED_ATTEMPTS = 5
_MOUNTED_DELAY_S = 0.5

# Given in place of a passphrase the config does not name. An unencrypted image ignores
# it, and an encrypted one refuses it, where macOS would ask for one in a dialog.
_NO_PASSPHRASE = "nbkp: no passphrase-id"  # noqa: S105 -- a placeholder, not a secret
_REFUSED = "incorrect passphrase"

# macOS creates and removes the directories of this one itself. A user cannot.
_MANAGED_MOUNTPOINTS = PurePath("/Volumes")


class RunFn(Protocol):
    """Runs a command on this Mac, for a limited time."""

    def __call__(
        self,
        cmd: list[str],
        *,
        stdin: str | None = None,
        timeout_s: int = _PROBE_TIMEOUT_S,
    ) -> subprocess.CompletedProcess[str]:
        """Run *cmd* and return its result; *stdin* is fed to it."""
        ...


@dataclass(frozen=True)
class OpenStep:
    """What has to be opened next, before a volume can be mounted."""

    step: LifecycleStep
    command: list[str]
    """Opens it without mounting it, with a passphrase on stdin."""
    passphrase_id: str | None
    """Unlocks it. ``None`` when the config names none."""
    passphrase_key: str = "passphrase-id"  # noqa: S105 -- a config key, not a secret
    """The config key that would name it."""


@dataclass(frozen=True)
class CloseStep:
    """What is open, and how to close it again."""

    step: LifecycleStep
    command: list[str]
    detaches_image: bool = False
    """Whether that closes all that the disk image holds."""


@dataclass(frozen=True)
class VolumeProblem:
    """Why the volume cannot be told in what is open."""

    reason: MountFailureKind
    failure: LifecycleFailure


@dataclass(frozen=True)
class TargetState:
    """The state of a volume that ``diskutil`` mounts."""

    present: bool
    unlocked: bool | None = None
    """``None`` when it is not encrypted."""
    attached: bool | None = None
    """Whether its image is attached. ``None`` for a volume that is in none, and for one
    in an encrypted image, which attaching unlocks."""
    device: str | None = None
    """What ``diskutil`` mounts and unmounts, once open."""
    mountpoint: str | None = None
    image_mountpoints: tuple[str, ...] = ()
    """Where all that its disk image holds is mounted, this volume included."""
    opening: OpenStep | None = None
    """What to open next. ``None`` once it can be mounted, or never can."""
    closings: tuple[CloseStep, ...] = ()
    """What to close once it is unmounted, in order."""
    problem: VolumeProblem | None = None


class MacosTarget(Protocol):
    """What tells one kind of volume from another on macOS."""

    @property
    def encrypted(self) -> bool:
        """Return whether its config names a passphrase."""
        ...

    @property
    def absent(self) -> LifecycleFailure:
        """Return what identifies the volume when it is not there."""
        ...

    def read(self, run: RunFn) -> TargetState:
        """
        Return its state, without opening it.

        Raises :class:`DeviceProbeError` when it cannot be read.
        """
        ...


def limited_command(cmd: list[str], timeout_s: int) -> list[str]:
    """Return the argument list that runs *cmd*, stopping it after *timeout_s*."""
    return ["sh", "-c", _LIMITED_SCRIPT, "sh", str(timeout_s), *cmd]


def bind_run(
    volume: Volume,
    resolved_endpoints: ResolvedEndpoints,
    run: VolumeCommandRunner,
) -> RunFn:
    """Return what runs a command for *volume*, for a limited time."""

    def run_limited(
        cmd: list[str],
        *,
        stdin: str | None = None,
        timeout_s: int = _PROBE_TIMEOUT_S,
    ) -> subprocess.CompletedProcess[str]:
        # Never the terminal's stdin, which a command could wait on.
        return run(
            limited_command(cmd, timeout_s),
            volume,
            resolved_endpoints,
            stdin=stdin if stdin is not None else "",
        )

    return run_limited


def read_plist(cmd: list[str], run: RunFn) -> dict[str, Any]:
    """
    Return the property list that *cmd* prints.

    ``diskutil`` describes an error in one too, so its exit status is only reported
    when it printed none. Raises :class:`DeviceProbeError` then.
    """
    result = run(cmd)
    try:
        parsed: dict[str, Any] = plistlib.loads(result.stdout.encode())
    except (plistlib.InvalidFileException, ExpatError, ValueError) as e:
        raise DeviceProbeError(
            " ".join(cmd[:2]),
            result.returncode,
            result.stderr.strip(),
        ) from e
    return parsed


def build_mount_command(device: str, path: str | None) -> list[str]:
    """
    Return the command that mounts *device*, at *path* when it is declared.

    A path in ``/Volumes`` is left to macOS, which names the directory after the
    volume: ``diskutil`` only takes a mountpoint that exists, and a user cannot create
    one there.
    """
    match path:
        case str() if PurePath(path).parent != _MANAGED_MOUNTPOINTS:
            return ["diskutil", "mount", "-mountPoint", path, device]
        case _:
            return ["diskutil", "mount", device]


def unlock_apfs_step(
    volume: str,
    passphrase_id: str | None,
    passphrase_key: str = "passphrase-id",  # noqa: S107 -- a config key, not a secret
) -> OpenStep:
    """Return the step that unlocks the APFS *volume*, a UUID or a device."""
    return OpenStep(
        LifecycleStep.UNLOCK,
        [
            *("diskutil", "apfs", "unlockVolume", volume),
            *("-stdinpassphrase", "-nomount"),
        ],
        passphrase_id,
        passphrase_key,
    )


def lock_apfs_step(device: str) -> CloseStep:
    """Return the step that locks the APFS volume *device*."""
    return CloseStep(
        LifecycleStep.LOCK,
        ["diskutil", "apfs", "lockVolume", device],
    )


def probe_macos_tools(
    volume: Volume,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner = run_on_volume,
    which: WhichFn = shutil.which,
) -> MountToolCapabilities:
    """Return whether this is a Mac, and one recent enough for the macOS engines."""
    if not check_command_available(
        volume,
        "diskutil",
        resolved_endpoints,
        run=run,
        which=which,
    ):
        return MountToolCapabilities(has_diskutil=False)
    version = (
        bind_run(volume, resolved_endpoints, run)(["sw_vers", "-productVersion"])
    ).stdout.strip()
    major = version.partition(".")[0]
    return MountToolCapabilities(
        has_diskutil=True,
        macos_version=version or None,
        macos_supported=int(major) >= OLDEST_SUPPORTED_MACOS
        if major.isdecimal()
        else None,
    )


def same_place(one: str, other: str) -> bool:
    """
    Return whether two paths of this Mac are the same file or directory.

    ``/tmp`` and ``/var`` are links into ``/private``, and macOS reports the latter.
    """
    return os.path.realpath(one) == os.path.realpath(other)


def _elsewhere(volume: Volume, mountpoint: str | None) -> bool:
    return (
        volume.path is not None
        and mountpoint is not None
        and not same_place(volume.path, mountpoint)
    )


def _missing_tool(command: str, returncode: int) -> str | None:
    """Return the program that *command* runs, when there is no such program."""
    return (
        PurePath(command.partition(" ")[0]).name
        if returncode == _COMMAND_NOT_FOUND
        else None
    )


def _step_failure(
    step: LifecycleStep,
    cmd: list[str],
    result: subprocess.CompletedProcess[str],
) -> LifecycleFailure:
    # diskutil prints some of its errors on stdout.
    return LifecycleFailure(
        step=step,
        exit_code=result.returncode,
        message=(result.stderr.strip() or result.stdout.strip()),
        timed_out=True if result.returncode in _STOPPED else None,
        tool=_missing_tool(cmd[0], result.returncode),
    )


def _probe_failure(error: DeviceProbeError) -> LifecycleFailure:
    return LifecycleFailure(
        command=error.command,
        exit_code=error.returncode,
        message=error.stderr,
        timed_out=True if error.returncode in _STOPPED else None,
        tool=_missing_tool(error.command, error.returncode),
    )


def _passphrase_refused(failure: LifecycleFailure) -> bool:
    return _REFUSED in (failure.message or "").lower()


def _without_passphrase_id(closed: MountResult, opening: OpenStep) -> MountResult:
    return replace(
        closed,
        failure_reason=MountFailureKind.PASSPHRASE_ID_MISSING,
        failure=LifecycleFailure(passphrase_key=opening.passphrase_key),
    )


def _open_failure_kind(opening: OpenStep) -> MountFailureKind:
    # Attaching an encrypted image unlocks it.
    return (
        MountFailureKind.ATTACH_FAILED
        if opening.passphrase_id is None
        else MountFailureKind.UNLOCK_FAILED
    )


def _closed(volume: Volume, state: TargetState) -> MountResult:
    """Return the failure of a volume left in *state*, whose reason is still to add."""
    return MountResult(
        volume.slug,
        success=False,
        device_present=True,
        attached=state.attached,
        unlocked=state.unlocked,
        mounted=False if state.unlocked is None else None,
    )


def _kind_of[K: (MountFailureKind, UmountFailureKind)](
    failed: K,
    failure: LifecycleFailure,
) -> K:
    kind = type(failed)
    # Calling the class gives the member as ``K``, which ty reads as ``str`` otherwise.
    return kind(kind.TOOL_NOT_AVAILABLE) if failure.tool is not None else failed


def _is_not_mounted(state: TargetState) -> bool:
    return state.mountpoint is None


def _is_busy(result: subprocess.CompletedProcess[str]) -> bool:
    output = f"{result.stdout} {result.stderr}".lower()
    return (
        result.returncode != 0
        and result.returncode not in _STOPPED
        and any(signature in output for signature in _BUSY_SIGNATURES)
    )


@dataclass(frozen=True)
class MacosEngine:
    """Opens and closes *target*, and mounts and unmounts it with ``diskutil``."""

    target: MacosTarget
    sleep: Callable[[float], None] = time.sleep
    """Paces the attempts at unmounting a volume that is busy."""

    @property
    def encrypted(self) -> bool:
        """Return whether the volume is unlocked first: its config says with what."""
        return self.target.encrypted

    def mount(
        self,
        volume: Volume,
        resolved_endpoints: ResolvedEndpoints,
        passphrase_fn: CredentialFn,
        *,
        on_found: Callable[[FoundState], None],
        run: VolumeCommandRunner,
    ) -> MountResult:
        """Unlock and mount the volume, doing nothing to one already mounted."""
        limited = bind_run(volume, resolved_endpoints, run)
        try:
            return self._mount(volume, passphrase_fn, on_found=on_found, run=limited)
        except DeviceProbeError as e:
            failure = _probe_failure(e)
            return MountResult(
                volume.slug,
                success=False,
                failure_reason=_kind_of(MountFailureKind.PROBE_FAILED, failure),
                failure=failure,
            )

    def _mount(
        self,
        volume: Volume,
        passphrase_fn: CredentialFn,
        *,
        on_found: Callable[[FoundState], None],
        run: RunFn,
    ) -> MountResult:
        found = self.target.read(run)
        if not found.present:
            return MountResult(
                volume.slug,
                success=False,
                failure_reason=MountFailureKind.DEVICE_NOT_PRESENT,
                failure=self.target.absent,
                device_present=False,
            )
        on_found(
            FoundState(
                unlocked=found.unlocked,
                mounted=found.mountpoint is not None,
                attached=found.attached,
            ),
        )
        match self._open(volume, found, passphrase_fn, run):
            case MountResult() as failed:
                return failed
            case TargetState(problem=VolumeProblem() as problem) as opened:
                return replace(
                    _closed(volume, opened),
                    mounted=False,
                    failure_reason=problem.reason,
                    failure=problem.failure,
                )
            case TargetState() as opened:
                return self._mount_open(volume, opened, run)

    def _open(
        self,
        volume: Volume,
        found: TargetState,
        passphrase_fn: CredentialFn,
        run: RunFn,
    ) -> TargetState | MountResult:
        """Attach the image of the volume and unlock it, as far as it needs."""
        state = found
        opened: OpenStep | None = None
        # A loop: what comes next is only known once the step before is done.
        while (opening := state.opening) is not None and opening != opened:
            refused = self._run_open_step(volume, state, opening, passphrase_fn, run)
            if refused is not None:
                return refused
            opened = opening
            state = self.target.read(run)
        return (
            state
            if opened is None
            or state.problem is not None
            or (state.opening is None and state.device is not None)
            else replace(
                _closed(volume, state),
                failure_reason=_open_failure_kind(opened),
                # Open, but no device found: no command failed.
                failure=LifecycleFailure(step=opened.step),
            )
        )

    def _run_open_step(
        self,
        volume: Volume,
        state: TargetState,
        opening: OpenStep,
        passphrase_fn: CredentialFn,
        run: RunFn,
    ) -> MountResult | None:
        """Take one step, and return why it failed."""
        closed = _closed(volume, state)
        passphrase_id = opening.passphrase_id
        if passphrase_id is None and opening.step is LifecycleStep.UNLOCK:
            return _without_passphrase_id(closed, opening)
        try:
            # Never empty: retrieving it refuses that. macOS would ask for one instead.
            passphrase = (
                passphrase_fn(passphrase_id)
                if passphrase_id is not None
                else _NO_PASSPHRASE
            )
        except CredentialError as e:
            return replace(
                closed,
                failure_reason=MountFailureKind.PASSPHRASE_NOT_AVAILABLE,
                failure=LifecycleFailure(
                    passphrase_id=passphrase_id,
                    credential_error=e,
                ),
            )
        result = run(opening.command, stdin=passphrase, timeout_s=_CHANGE_TIMEOUT_S)
        if result.returncode == 0:
            return None
        failure = _step_failure(opening.step, opening.command, result)
        return (
            _without_passphrase_id(closed, opening)
            if passphrase_id is None and _passphrase_refused(failure)
            else replace(
                closed,
                failure_reason=_kind_of(_open_failure_kind(opening), failure),
                failure=failure,
            )
        )

    def _mount_open(
        self,
        volume: Volume,
        state: TargetState,
        run: RunFn,
    ) -> MountResult:
        opened = MountResult(
            volume.slug,
            success=True,
            device_present=True,
            attached=state.attached,
            unlocked=state.unlocked,
        )
        if state.mountpoint is None and state.device is not None:
            command = build_mount_command(state.device, volume.path)
            result = run(command, timeout_s=_CHANGE_TIMEOUT_S)
            if result.returncode != 0:
                failure = _step_failure(LifecycleStep.MOUNT, command, result)
                return replace(
                    opened,
                    success=False,
                    mounted=False,
                    failure_reason=_kind_of(MountFailureKind.MOUNT_FAILED, failure),
                    failure=failure,
                )
            state = self._read_mounted(run)
        mounted = replace(
            opened,
            mounted=state.mountpoint is not None,
            effective_path=state.mountpoint,
        )
        if state.mountpoint is None:
            return replace(
                mounted,
                success=False,
                failure_reason=MountFailureKind.MOUNT_FAILED,
                failure=LifecycleFailure(step=LifecycleStep.MOUNT),
            )
        elif _elsewhere(volume, state.mountpoint):
            return replace(
                mounted,
                success=False,
                failure_reason=MountFailureKind.MOUNTED_ELSEWHERE,
                failure=LifecycleFailure(mounted_at=state.mountpoint),
            )
        else:
            return mounted

    def _read_mounted(self, run: RunFn) -> TargetState:
        """Read the state of a volume just mounted, until it has its mountpoint."""
        states = Retrying(
            stop=stop_after_attempt(_MOUNTED_ATTEMPTS),
            wait=wait_fixed(_MOUNTED_DELAY_S),
            retry=retry_if_result(_is_not_mounted),
            retry_error_callback=lambda state: (
                state.outcome.result() if state.outcome is not None else None
            ),
            sleep=self.sleep,
        )
        return states(lambda: self.target.read(run))

    def umount(
        self,
        volume: Volume,
        resolved_endpoints: ResolvedEndpoints,
        *,
        goal: UmountGoal,
        run: VolumeCommandRunner,
    ) -> UmountResult:
        """Unmount the volume and lock or detach it, as far as *goal* asks."""
        done = UmountResult(volume.slug, success=True, kept=goal.kept)
        if not (goal.unmount or goal.lock or goal.detach):
            return done
        limited = bind_run(volume, resolved_endpoints, run)
        try:
            state = self.target.read(limited)
        except DeviceProbeError as e:
            failure = _probe_failure(e)
            return _failed_umount(volume, UmountFailureKind.PROBE_FAILED, failure)
        unmount_failure = (
            self._run_unless_busy(
                ["diskutil", "unmount", state.device],
                LifecycleStep.UMOUNT,
                limited,
            )
            if goal.unmount
            and state.mountpoint is not None
            and state.device is not None
            else None
        )
        if unmount_failure is not None:
            return _failed_umount(
                volume,
                UmountFailureKind.UNMOUNT_FAILED,
                unmount_failure,
            )
        # A loop: what is around the volume is only closed once the volume is.
        for closing in state.closings:
            detaching = closing.step is LifecycleStep.DETACH
            if not (goal.detach if detaching else goal.lock):
                continue
            # Detaching the image would unmount the others too.
            if closing.detaches_image and any(
                m != state.mountpoint for m in state.image_mountpoints
            ):
                return replace(done, kept=KeepReason.IMAGE_IN_USE)
            close_failure = self._close(closing, limited)
            if close_failure is not None:
                return _failed_umount(
                    volume,
                    UmountFailureKind.DETACH_FAILED
                    if detaching
                    else UmountFailureKind.LOCK_FAILED,
                    close_failure,
                )
        return done

    def _close(self, closing: CloseStep, run: RunFn) -> LifecycleFailure | None:
        """
        Take the step *closing*, and return why it is still to be done.

        macOS locks an encrypted APFS volume itself once it is unmounted, and then
        fails to lock it again: only a volume left open is a failure.
        """
        failure = self._run_unless_busy(closing.command, closing.step, run)
        if failure is None:
            return None
        try:
            return failure if closing in self.target.read(run).closings else None
        except DeviceProbeError:
            return failure

    def _run_unless_busy(
        self,
        cmd: list[str],
        step: LifecycleStep,
        run: RunFn,
    ) -> LifecycleFailure | None:
        """Run *cmd*, again while the volume is busy, and return why it failed."""
        attempts = Retrying(
            stop=stop_after_attempt(_BUSY_ATTEMPTS),
            wait=wait_fixed(_BUSY_DELAY_S),
            retry=retry_if_result(_is_busy),
            retry_error_callback=lambda state: (
                state.outcome.result() if state.outcome is not None else None
            ),
            sleep=self.sleep,
        )
        result = attempts(lambda: run(cmd, timeout_s=_CHANGE_TIMEOUT_S))
        return _step_failure(step, cmd, result) if result.returncode != 0 else None

    def check(
        self,
        volume: Volume,
        resolved_endpoints: ResolvedEndpoints,
        *,
        tools: MountToolCapabilities | None,
        observation: MountObservation | None,
        run: VolumeCommandRunner,
    ) -> MountCapabilities:
        """
        Read the state of the volume.

        Unknown when it cannot be read, or when *tools* say that this is no Mac.
        """
        state = (
            observation
            if observation is not None
            else MountObservation()
            if tools is not None and tools.has_diskutil is False
            else self._observe(volume, bind_run(volume, resolved_endpoints, run))
        )
        return MountCapabilities(
            device_present=state.device_present,
            attached=state.attached,
            unlocked=state.unlocked,
            mounted=state.mounted,
            effective_path=state.effective_path,
            image_mountpoints=state.image_mountpoints,
            mount_failure_reason=state.mount_failure_reason,
        )

    def _observe(self, volume: Volume, run: RunFn) -> MountObservation:
        try:
            state = self.target.read(run)
        except DeviceProbeError:
            return MountObservation()
        return MountObservation(
            device_present=state.present,
            attached=state.attached,
            unlocked=state.unlocked,
            mounted=state.mountpoint is not None,
            effective_path=state.mountpoint,
            image_mountpoints=state.image_mountpoints,
            mount_failure_reason=MountFailureKind.MOUNTED_ELSEWHERE
            if _elsewhere(volume, state.mountpoint)
            else state.problem.reason
            if state.problem is not None
            else MountFailureKind.PASSPHRASE_ID_MISSING
            if state.opening is not None
            and state.opening.step is LifecycleStep.UNLOCK
            and state.opening.passphrase_id is None
            else None,
        )

    def effective_path(
        self,
        volume: Volume,
        resolved_endpoints: ResolvedEndpoints,
        *,
        run: VolumeCommandRunner,
    ) -> str | None:
        """Return the declared path, else where macOS mounted the volume."""
        return (
            volume.path
            if volume.path is not None
            else self.target.read(bind_run(volume, resolved_endpoints, run)).mountpoint
        )


def _failed_umount(
    volume: Volume,
    failed: UmountFailureKind,
    failure: LifecycleFailure,
) -> UmountResult:
    return UmountResult(
        volume.slug,
        success=False,
        failure_reason=_kind_of(failed, failure),
        failure=failure,
    )
