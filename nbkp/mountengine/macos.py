"""
Mounting on macOS, with ``diskutil``: what the engines that use it share.

An engine says how to find, open and close its kind of volume
(:class:`MacosTarget`), and :class:`MacosEngine` does the rest. Opening is what comes
before mounting: unlocking an encrypted volume, or attaching an unencrypted image. The
volumes are those of the Mac nbkp runs on: the config accepts these engines for local
volumes only.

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
class TargetState:
    """The state of a volume that ``diskutil`` mounts."""

    present: bool
    unlocked: bool | None = None
    """``None`` when it is not encrypted."""
    attached: bool | None = None
    """Whether an unencrypted image is attached. ``None`` for the others."""
    device: str | None = None
    """What ``diskutil`` mounts and unmounts, once open."""
    closable: str | None = None
    """What is locked or detached again, once open."""
    mountpoint: str | None = None
    image_mountpoints: tuple[str, ...] = ()
    """Where all that its disk image holds is mounted, this volume included."""

    @property
    def open(self) -> bool:
        """Return whether it can be mounted as it is."""
        return self.unlocked is not False and self.attached is not False


@dataclass(frozen=True)
class AttachedImage:
    """A disk image that macOS has attached, whoever attached it."""

    path: str
    devices: tuple[str, ...]
    """The disk of the image, then its partitions and what they hold."""
    volume: str
    """The device that ``diskutil`` mounts and unmounts."""
    mountpoint: str | None
    mountpoints: tuple[str, ...]
    """Where all it holds is mounted."""


class MacosTarget(Protocol):
    """What tells one kind of volume from another on macOS."""

    @property
    def passphrase_id(self) -> str | None:
        """Return the id of the passphrase that unlocks it, ``None`` without one."""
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

    def open_command(self) -> list[str]:
        """Return the command that opens it, unmounted, with a passphrase on stdin."""
        ...

    def close_command(self, closable: str) -> list[str]:
        """Return the command that locks or detaches *closable*."""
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


def read_attached_images(run: RunFn) -> list[AttachedImage]:
    """
    Return the disk images that are attached.

    Never from ``diskutil image info``, which opens the image it describes, and so asks
    for its passphrase in a dialog. Raises :class:`DeviceProbeError` when they cannot be
    read.
    """
    listed = read_plist(["hdiutil", "info", "-plist"], run)
    # An entity has no device while its image is being attached or detached, which
    # another program may be doing at any time.
    entities_by_path = {
        image["image-path"]: [
            entity
            for entity in image.get("system-entities", [])
            if entity.get("dev-entry")
        ]
        for image in listed.get("images", [])
        if image.get("image-path")
    }
    return [
        _attached_image(path, entities)
        for path, entities in entities_by_path.items()
        if entities
    ]


def _attached_image(path: str, entities: list[dict[str, Any]]) -> AttachedImage:
    # The whole disk comes first, and its volume last, after its partitions and the
    # APFS container.
    volume = next((e for e in entities if e.get("mount-point")), entities[-1])
    return AttachedImage(
        path=path,
        devices=tuple(e["dev-entry"] for e in entities),
        volume=volume["dev-entry"],
        mountpoint=volume.get("mount-point") or None,
        mountpoints=tuple(e["mount-point"] for e in entities if e.get("mount-point")),
    )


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


def _without_passphrase_id(closed: MountResult) -> MountResult:
    return replace(
        closed,
        failure_reason=MountFailureKind.PASSPHRASE_ID_MISSING,
        failure=LifecycleFailure(),
    )


def _kind_of[K: (MountFailureKind, UmountFailureKind)](
    failed: K,
    failure: LifecycleFailure,
) -> K:
    kind = type(failed)
    # Calling the class gives the member as ``K``, which ty reads as ``str`` otherwise.
    return kind(kind.TOOL_NOT_AVAILABLE) if failure.tool is not None else failed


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
        return self.target.passphrase_id is not None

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
        match found if found.open else self._open(volume, found, passphrase_fn, run):
            case MountResult() as failed:
                return failed
            case TargetState() as opened:
                return self._mount_open(volume, opened, run)

    def _open(
        self,
        volume: Volume,
        found: TargetState,
        passphrase_fn: CredentialFn,
        run: RunFn,
    ) -> TargetState | MountResult:
        """Unlock the volume, or attach its unencrypted image."""
        closed = MountResult(
            volume.slug,
            success=False,
            device_present=True,
            attached=found.attached,
            unlocked=found.unlocked,
            mounted=False if found.unlocked is None else None,
        )
        passphrase_id = self.target.passphrase_id
        if passphrase_id is None and found.unlocked is False:
            return _without_passphrase_id(closed)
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
        step, failed = (
            (LifecycleStep.UNLOCK, MountFailureKind.UNLOCK_FAILED)
            if passphrase_id is not None
            else (LifecycleStep.ATTACH, MountFailureKind.ATTACH_FAILED)
        )
        command = self.target.open_command()
        result = run(
            command,
            stdin=passphrase,
            timeout_s=_CHANGE_TIMEOUT_S,
        )
        failure = _step_failure(step, command, result)
        if result.returncode != 0:
            return (
                _without_passphrase_id(closed)
                if passphrase_id is None and _passphrase_refused(failure)
                else replace(
                    closed,
                    failure_reason=_kind_of(failed, failure),
                    failure=failure,
                )
            )
        state = self.target.read(run)
        return (
            state
            if state.open and state.device is not None
            else replace(
                closed,
                failure_reason=failed,
                # Open, but no device found: no command failed.
                failure=LifecycleFailure(step=step),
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
            state = self.target.read(run)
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
        wanted, step, failed = (
            (goal.lock, LifecycleStep.LOCK, UmountFailureKind.LOCK_FAILED)
            if self.encrypted
            else (goal.detach, LifecycleStep.DETACH, UmountFailureKind.DETACH_FAILED)
        )
        # Detaching the image would unmount the others too.
        if wanted and any(m != state.mountpoint for m in state.image_mountpoints):
            return replace(done, kept=KeepReason.IMAGE_IN_USE)
        close_failure = (
            self._close(state.closable, step, limited)
            if wanted and state.closable is not None
            else None
        )
        return (
            _failed_umount(volume, failed, close_failure)
            if close_failure is not None
            else done
        )

    def _close(
        self,
        closable: str,
        step: LifecycleStep,
        run: RunFn,
    ) -> LifecycleFailure | None:
        """
        Lock or detach *closable*, and return why it is still open.

        macOS locks an encrypted APFS volume itself once it is unmounted, and then
        fails to lock it again: only a volume left open is a failure.
        """
        failure = self._run_unless_busy(
            self.target.close_command(closable),
            step,
            run,
        )
        if failure is None:
            return None
        try:
            return failure if self.target.read(run).open else None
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
            else MountFailureKind.PASSPHRASE_ID_MISSING
            if state.unlocked is False and not self.encrypted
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
