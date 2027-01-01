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

import enum
import os
import plistlib
import shutil
import subprocess
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from functools import partial
from pathlib import PurePath
from typing import Any, Protocol
from xml.parsers.expat import ExpatError

from tenacity import Retrying, retry_if_result, stop_after_attempt, wait_fixed

from nbkp.config import CredentialId, Volume
from nbkp.credentials import CredentialError, CredentialFn
from nbkp.fsprotocol import NEAREST_DIR_SEARCHABLE_SCRIPT
from nbkp.mountengine.capabilities import MountCapabilities, MountToolCapabilities
from nbkp.mountengine.comparison import DriveField, FieldCheck, same
from nbkp.mountengine.errors import DeviceProbeError
from nbkp.mountengine.observation import MountObservation
from nbkp.mountengine.readings import read_until
from nbkp.mountengine.restore import FoundState, KeepReason, UmountGoal
from nbkp.mountengine.results import (
    CompactFailureKind,
    CompactResult,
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
CHANGE_TIMEOUT_S = 300
"""How long a command that changes a volume may take."""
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
    "failed to eject",
)
# What diskutil fails with when macOS unmounted the volume first, such as one on a drive
# that was pulled out. The state read after the last step tells whether it is true.
_ALREADY_UNMOUNTED = "already unmounted"
_BUSY_ATTEMPTS = 5
_BUSY_DELAY_S = 2.0

# While macOS attaches many images, what it says of one can lag behind what it did. The
# man pages of diskutil and hdiutil do not say when a change shows.
_LAG_ATTEMPTS = 5
_LAG_DELAY_S = 0.5
# It can also leave out an image that is attached, which then looks closed.
_CLOSED_IN_A_ROW = 3
_UMOUNT_ATTEMPTS = 2

_STILL_OPEN = "macOS still shows it as open"

# Given in place of a passphrase the config does not name. An unencrypted image ignores
# it, and an encrypted one refuses it, where macOS would ask for one in a dialog.
NO_PASSPHRASE = "nbkp: no passphrase-id"  # noqa: S105 -- a placeholder, not a secret
"""What a command that opens an image gets when the config names no passphrase."""
_REFUSED = "incorrect passphrase"

# What reading a disk fails with once the file it is made of is gone for good. Not any
# failure: another user's disk cannot be read either.
_DEAD_DISK_SIGNATURES = ("Input/output error", "Device not configured")

ENCRYPTED = "encrypted"
"""What the check of an encryption says of one, however it is done."""

# macOS creates and removes the directories of this one itself. A user cannot.
_MANAGED_MOUNTPOINTS = PurePath("/Volumes")


# What is wrong with a passphrase, or with the lack of one, in the terms of a mount.
_MOUNT_FAILURE_OF: Mapping[CompactFailureKind | None, MountFailureKind] = {
    CompactFailureKind.PASSPHRASE_ID_MISSING: MountFailureKind.PASSPHRASE_ID_MISSING,
    CompactFailureKind.PASSPHRASE_NOT_AVAILABLE: (
        MountFailureKind.PASSPHRASE_NOT_AVAILABLE
    ),
    CompactFailureKind.PASSPHRASE_REFUSED: MountFailureKind.UNLOCK_FAILED,
}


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
    passphrase_id: CredentialId | None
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
    image_disk: str | None = None
    """The disk that its image is attached as."""
    image_mountpoints: tuple[str, ...] = ()
    """Where all that its disk image holds is mounted, this volume included."""
    opening: OpenStep | None = None
    """What to open next. ``None`` once it can be mounted, or never can."""
    closings: tuple[CloseStep, ...] = ()
    """What to close once it is unmounted, in order."""
    problem: VolumeProblem | None = None

    @property
    def is_left_over(self) -> bool:
        """Return whether its image is gone, or is another file by now."""
        return not self.present or (
            self.problem is not None
            and self.problem.reason is MountFailureKind.IMAGE_LEFT_OPEN
        )


class CompactFn(Protocol):
    """Compacts the disk image that a detached volume is in."""

    def __call__(
        self,
        passphrase_fn: CredentialFn,
        run: RunFn,
        *,
        sleep: Callable[[float], None],
    ) -> CompactResult:
        """Return what came of it: a failure is a result."""
        ...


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

    def compare(self, run: RunFn) -> tuple[FieldCheck, ...] | None:
        """
        Compare it with what the config says, ``None`` when it is not attached.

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


def read_plist(cmd: list[str], run: RunFn) -> Any:  # noqa: ANN401 -- a plist
    """
    Return the property list that *cmd* prints.

    ``diskutil`` describes an error in one too, so its exit status is only reported
    when it printed none. Raises :class:`DeviceProbeError` then.
    """
    result = run(cmd)
    try:
        return plistlib.loads(result.stdout.encode())
    except (plistlib.InvalidFileException, ExpatError, ValueError) as e:
        raise DeviceProbeError(
            " ".join(cmd[:2]),
            result.returncode,
            result.stderr.strip(),
        ) from e


def read_info(device: str, run: RunFn) -> dict[str, Any]:
    """Return what ``diskutil`` says of *device*, nothing when it is gone."""
    info = read_plist(["diskutil", "info", "-plist", device], run)
    return {} if info.get("Error") else info


def is_encrypted(info: Mapping[str, Any]) -> bool:
    """Return whether ``diskutil info`` describes an encrypted APFS volume."""
    # Not `Encryption`, which is also true of what the Mac itself encrypts.
    return info.get("FileVault") is True or info.get("Locked") is True


def compare_encryption(field: DriveField, *, found: bool) -> FieldCheck:
    """Compare what the config has a passphrase for with whether it is encrypted."""
    return same(field, ENCRYPTED, ENCRYPTED if found else None)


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
    passphrase_id: CredentialId | None,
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


def read_image_absence(image: str, run: RunFn) -> TargetState | None:
    """Return the state of a volume whose *image* is not there, ``None`` if it is."""
    if run(["test", "-e", image]).returncode == 0:
        return None
    nearest = run(["sh", "-c", NEAREST_DIR_SEARCHABLE_SCRIPT, "sh", image])
    return TargetState(
        present=False,
        problem=VolumeProblem(
            MountFailureKind.IMAGE_UNREADABLE,
            LifecycleFailure(image=image, directory=nearest.stderr.strip() or None),
        )
        if nearest.returncode != 0
        else None,
    )


def left_open(state: TargetState, absence: TargetState) -> TargetState:
    """
    Return the state of a volume that is open, though its image is not there.

    There is nothing to open or mount, only what the drive that was pulled out left.
    """
    return replace(state, present=False, opening=None, problem=absence.problem)


class _ImageDisk(enum.Enum):
    """What has become of the disk that an image is attached as."""

    WORKS = enum.auto()
    CUT_OFF = enum.auto()
    """It lost the file it is made of. macOS cuts it off when the drive with the file is
    pulled out, and it stays so once the drive is back. Files can still seem to be
    written to it."""
    GONE = enum.auto()
    """macOS closed it since it was listed."""


def _inspect_disk(
    image: str,
    disk: str,
    before: Mapping[str, int],
    run: RunFn,
) -> _ImageDisk:
    """
    Return whether the *disk* that *image* is attached as still works.

    One that was there before the drive of the image was attached before that drive was
    last plugged in: macOS numbers what it registers in order. *before* has the numbers
    from before the image was listed: another one since then is of another image, which
    got the name of the disk once macOS closed this one. Raises
    :class:`DeviceProbeError`.
    """
    drive = run(["/usr/bin/stat", "-L", "-f", "%Sd", image]).stdout.strip()
    numbers = _read_registry_numbers(run)
    attached = numbers.get(PurePath(disk).name)
    # A network share has none.
    plugged_in = numbers.get(drive)
    if attached is None or attached != before.get(PurePath(disk).name):
        return _ImageDisk.GONE
    is_older = plugged_in is not None and attached < plugged_in
    return (
        _ImageDisk.CUT_OFF
        if is_older or _is_unreadable(disk, run)
        else _ImageDisk.WORKS
    )


def _read_registry_numbers(run: RunFn) -> dict[str, int]:
    """Return the number of each disk. Raises :class:`DeviceProbeError`."""
    media = read_plist(["ioreg", "-r", "-c", "IOMedia", "-d", "1", "-a"], run)
    return {
        entry["BSD Name"]: entry["IORegistryEntryID"]
        for entry in media
        if "BSD Name" in entry
    }


def _is_unreadable(disk: str, run: RunFn) -> bool:
    """
    Return whether reading *disk* fails as it does without its file.

    That also tells when the drive was not unplugged, but unmounted by force. It is no
    proof of the opposite, as macOS may answer from memory.
    """
    raw = disk.replace("/dev/disk", "/dev/rdisk", 1)
    # The one of macOS: another one in PATH may word its errors in its own way.
    result = run(["/bin/dd", f"if={raw}", "of=/dev/null", "bs=4096", "count=1"])
    return result.returncode != 0 and any(
        signature in result.stderr for signature in _DEAD_DISK_SIGNATURES
    )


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


def step_failure(
    step: LifecycleStep,
    cmd: list[str],
    result: subprocess.CompletedProcess[str],
) -> LifecycleFailure:
    """Return the facts of the *step* whose command *cmd* failed with *result*."""
    # diskutil prints some of its errors on stdout.
    return LifecycleFailure(
        step=step,
        exit_code=result.returncode,
        message=(result.stderr.strip() or result.stdout.strip()),
        timed_out=True if result.returncode in _STOPPED else None,
        tool=_missing_tool(cmd[0], result.returncode),
    )


def probe_failure(error: DeviceProbeError) -> LifecycleFailure:
    """Return the facts of a state that could not be read."""
    return LifecycleFailure(
        command=error.command,
        exit_code=error.returncode,
        message=error.stderr,
        timed_out=True if error.returncode in _STOPPED else None,
        tool=_missing_tool(error.command, error.returncode),
    )


def _failed_by_compacting(
    volume: Volume,
    found: TargetState,
    compaction: CompactResult | None,
) -> MountResult | None:
    """
    Return the failure of a volume whose passphrase compacting it already tried.

    Attaching the image would fail the same way, and no passphrase is tried twice.
    """
    reason = _MOUNT_FAILURE_OF.get(
        compaction.failure_reason if compaction is not None else None,
    )
    return (
        replace(
            _closed(volume, found),
            failure_reason=reason,
            failure=compaction.failure,
        )
        if compaction is not None and reason is not None
        else None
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


def _shows_opened(state: TargetState, opened: list[OpenStep]) -> bool:
    """
    Return whether *state* shows what the steps *opened* did.

    It then says what comes next: another step, mounting a device, or a problem. One
    that asks for a step already taken was read too early, as was one that is open but
    has no device yet.
    """
    return state.problem is not None or (
        state.opening not in opened
        if state.opening is not None
        else state.device is not None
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


def _closings(state: TargetState, goal: UmountGoal) -> list[CloseStep]:
    """Return what to close of the volume, as far as *goal* asks."""
    return [
        closing
        for closing in state.closings
        if (goal.detach if closing.step is LifecycleStep.DETACH else goal.lock)
    ]


def _left_open(
    state: TargetState,
    goal: UmountGoal,
    *,
    image_in_use: bool,
) -> LifecycleStep | None:
    """
    Return the first step that is still to do for *goal*.

    Another volume that uses the image, *image_in_use*, keeps it attached.
    """
    if goal.unmount and state.mountpoint is not None:
        return LifecycleStep.UMOUNT
    return next(
        (
            closing.step
            for closing in _closings(state, goal)
            if not (image_in_use and closing.detaches_image)
        ),
        None,
    )


def _umount_failure_of(step: LifecycleStep) -> UmountFailureKind:
    match step:
        case LifecycleStep.UMOUNT:
            return UmountFailureKind.UNMOUNT_FAILED
        case LifecycleStep.DETACH:
            return UmountFailureKind.DETACH_FAILED
        case _:
            return UmountFailureKind.LOCK_FAILED


def _is_still_open(result: UmountResult) -> bool:
    return result.failure is not None and result.failure.message == _STILL_OPEN


def _is_busy(result: subprocess.CompletedProcess[str]) -> bool:
    return (
        result.returncode != 0
        and result.returncode not in _STOPPED
        and _says_busy(f"{result.stdout} {result.stderr}")
    )


def _says_busy(output: str) -> bool:
    return any(signature in output.lower() for signature in _BUSY_SIGNATURES)


@dataclass(frozen=True)
class MacosEngine:
    """Opens and closes *target*, and mounts and unmounts it with ``diskutil``."""

    target: MacosTarget
    sleep: Callable[[float], None] = time.sleep
    """Paces the attempts at unmounting a volume that is busy."""
    compact: CompactFn | None = None
    """Runs before anything is opened. ``None`` for what is not to be compacted."""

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
            failure = probe_failure(e)
            return MountResult(
                volume.slug,
                success=False,
                failure_reason=_kind_of(MountFailureKind.PROBE_FAILED, failure),
                failure=failure,
            )

    def _read_found(self, run: RunFn) -> TargetState:
        """
        Return the state that the volume is found in, before anything is done to it.

        Only then is its image looked at: the disk of one that was just attached may not
        be readable yet. Raises :class:`DeviceProbeError`.
        """
        # macOS may be closing what was on a drive that was pulled out.
        reads = Retrying(
            stop=stop_after_attempt(_LAG_ATTEMPTS),
            wait=wait_fixed(_LAG_DELAY_S),
            retry=retry_if_result(lambda found: found[1] is _ImageDisk.GONE),
            retry_error_callback=lambda last: (
                last.outcome.result() if last.outcome is not None else None
            ),
            sleep=self.sleep,
        )
        state, disk = reads(lambda: self._read_with_disk(run))
        return (
            replace(
                state,
                opening=None,
                problem=VolumeProblem(
                    MountFailureKind.IMAGE_LEFT_OPEN,
                    replace(self.target.absent, left_over=state.image_disk),
                ),
            )
            if disk in {_ImageDisk.CUT_OFF, _ImageDisk.GONE}
            else state
        )

    def _read_with_disk(self, run: RunFn) -> tuple[TargetState, _ImageDisk | None]:
        """Return the state, and that of the disk of an image that is there and open."""
        image = self.target.absent.image
        before = _read_registry_numbers(run) if image is not None else {}
        state = self.target.read(run)
        disk = state.image_disk
        return state, (
            _inspect_disk(image, disk, before, run)
            if state.present and image is not None and disk is not None
            else None
        )

    def _mount(
        self,
        volume: Volume,
        passphrase_fn: CredentialFn,
        *,
        on_found: Callable[[FoundState], None],
        run: RunFn,
    ) -> MountResult:
        found = self._read_found(run)
        if not found.present and found.problem is not None:
            return MountResult(
                volume.slug,
                success=False,
                failure_reason=found.problem.reason,
                failure=found.problem.failure,
            )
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
        # Only what is closed: whoever attached the image is using it.
        compaction = (
            self.compact(passphrase_fn, run, sleep=self.sleep)
            if self.compact is not None and not found.closings
            else None
        )
        failed = _failed_by_compacting(volume, found, compaction)
        return (
            failed
            if failed is not None
            else replace(
                self._open_and_mount(volume, found, passphrase_fn, run),
                compaction=compaction,
            )
        )

    def _open_and_mount(
        self,
        volume: Volume,
        found: TargetState,
        passphrase_fn: CredentialFn,
        run: RunFn,
    ) -> MountResult:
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
        opened: list[OpenStep] = []
        # A loop: what comes next is only known once the step before is done.
        while (opening := state.opening) is not None and opening not in opened:
            refused = self._run_open_step(volume, state, opening, passphrase_fn, run)
            if refused is not None:
                return refused
            opened.append(opening)
            state = self._read_until(partial(_shows_opened, opened=opened), run)
        return (
            state
            if not opened or _shows_opened(state, opened)
            else replace(
                _closed(volume, state),
                failure_reason=_open_failure_kind(opened[-1]),
                # No command failed: macOS never showed what the last one did.
                failure=LifecycleFailure(step=opened[-1].step),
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
                passphrase_fn(passphrase_id).get_secret_value()
                if passphrase_id is not None
                else NO_PASSPHRASE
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
        result = run(opening.command, stdin=passphrase, timeout_s=CHANGE_TIMEOUT_S)
        if result.returncode == 0:
            return None
        failure = step_failure(opening.step, opening.command, result)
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
            result = run(command, timeout_s=CHANGE_TIMEOUT_S)
            if result.returncode != 0:
                failure = step_failure(LifecycleStep.MOUNT, command, result)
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
        return self._read_until(lambda state: state.mountpoint is not None, run)

    def _read_until(
        self,
        expected: Callable[[TargetState], bool],
        run: RunFn,
        *,
        in_a_row: int = 1,
    ) -> TargetState:
        return read_until(
            lambda: self.target.read(run),
            expected,
            attempts=_LAG_ATTEMPTS,
            delay_s=_LAG_DELAY_S,
            sleep=self.sleep,
            in_a_row=in_a_row,
        )

    def umount(
        self,
        volume: Volume,
        resolved_endpoints: ResolvedEndpoints,
        *,
        goal: UmountGoal,
        run: VolumeCommandRunner,
    ) -> UmountResult:
        """Unmount the volume and lock or detach it, as far as *goal* asks."""
        if not (goal.unmount or goal.lock or goal.detach):
            return UmountResult(volume.slug, success=True, kept=goal.kept)
        limited = bind_run(volume, resolved_endpoints, run)
        # From the state again: a volume that macOS left out looked closed, and nothing
        # was done to it.
        attempts = Retrying(
            stop=stop_after_attempt(_UMOUNT_ATTEMPTS),
            retry=retry_if_result(_is_still_open),
            retry_error_callback=lambda state: (
                state.outcome.result() if state.outcome is not None else None
            ),
            sleep=self.sleep,
        )
        try:
            return attempts(lambda: self._umount_and_verify(volume, goal, limited))
        except DeviceProbeError as e:
            failure = probe_failure(e)
            return _failed_umount(volume, UmountFailureKind.PROBE_FAILED, failure)

    def _umount_and_verify(
        self,
        volume: Volume,
        goal: UmountGoal,
        run: RunFn,
    ) -> UmountResult:
        """Take the steps that *goal* asks for, and fail if macOS shows one undone."""
        result = self._umount(volume, goal, run)
        if not result.success:
            return result
        left_open = partial(
            _left_open,
            goal=goal,
            image_in_use=result.kept is KeepReason.IMAGE_IN_USE,
        )
        step = left_open(
            self._read_until(
                lambda state: left_open(state) is None,
                run,
                in_a_row=_CLOSED_IN_A_ROW,
            ),
        )
        return (
            result
            if step is None
            else _failed_umount(
                volume,
                _umount_failure_of(step),
                LifecycleFailure(step=step, message=_STILL_OPEN),
            )
        )

    def _umount(self, volume: Volume, goal: UmountGoal, run: RunFn) -> UmountResult:
        """Take the steps that *goal* asks for. Raises :class:`DeviceProbeError`."""
        done = UmountResult(volume.slug, success=True, kept=goal.kept)
        state = self._read_found(run)
        unmount_failure = (
            self._unmount(state.device, run, is_left_over=state.is_left_over)
            if goal.unmount
            and state.mountpoint is not None
            and state.device is not None
            else None
        )
        # macOS closes by itself what was on a drive that was pulled out, maybe now.
        if unmount_failure is not None and (
            not state.is_left_over or self.target.read(run).mountpoint is not None
        ):
            return _failed_umount(
                volume,
                UmountFailureKind.UNMOUNT_FAILED,
                unmount_failure,
            )
        # A loop: what is around the volume is only closed once the volume is.
        for closing in _closings(state, goal):
            # Detaching the image would unmount the others too.
            if closing.detaches_image and any(
                m != state.mountpoint for m in state.image_mountpoints
            ):
                return replace(done, kept=KeepReason.IMAGE_IN_USE)
            close_failure = self._close(closing, run)
            if close_failure is not None:
                return _failed_umount(
                    volume,
                    _umount_failure_of(closing.step),
                    close_failure,
                )
        return done

    def _unmount(
        self,
        device: str,
        run: RunFn,
        *,
        is_left_over: bool,
    ) -> LifecycleFailure | None:
        """
        Unmount *device*, and return why it failed.

        By force when it *is_left_over* and that is what it takes: macOS refuses to
        unmount a volume whose last changes it cannot write, and never will. Not while
        a program has a file of it open. One that macOS unmounted first is no failure.
        """
        step = LifecycleStep.UMOUNT
        failure = self._run_unless_busy(["diskutil", "unmount", device], step, run)
        if failure is not None and _ALREADY_UNMOUNTED in (failure.message or ""):
            return None
        return (
            self._run_unless_busy(["diskutil", "unmount", "force", device], step, run)
            if is_left_over
            and failure is not None
            and failure.timed_out is not True
            and not _says_busy(failure.message or "")
            else failure
        )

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
        result = attempts(lambda: run(cmd, timeout_s=CHANGE_TIMEOUT_S))
        return step_failure(step, cmd, result) if result.returncode != 0 else None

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
            state = self._read_found(run)
        except DeviceProbeError:
            return MountObservation()
        if not state.present and state.problem is not None:
            return MountObservation(mount_failure_reason=state.problem.reason)
        return MountObservation(
            device_present=state.present,
            attached=state.attached,
            unlocked=state.unlocked,
            mounted=state.mountpoint is not None,
            effective_path=state.mountpoint,
            image_mountpoints=state.image_mountpoints,
            mount_failure_reason=None
            if not state.present
            else state.problem.reason
            if state.problem is not None
            else MountFailureKind.MOUNTED_ELSEWHERE
            if _elsewhere(volume, state.mountpoint)
            else MountFailureKind.PASSPHRASE_ID_MISSING
            if state.opening is not None
            and state.opening.step is LifecycleStep.UNLOCK
            and state.opening.passphrase_id is None
            else None,
        )

    def compare(
        self,
        volume: Volume,
        resolved_endpoints: ResolvedEndpoints,
        *,
        run: VolumeCommandRunner,
    ) -> tuple[FieldCheck, ...] | None:
        """Compare the volume with the config, without opening it."""
        return self.target.compare(bind_run(volume, resolved_endpoints, run))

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
