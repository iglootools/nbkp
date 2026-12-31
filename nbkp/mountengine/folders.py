"""
Opening an encrypted folder of a Linux host: what the engines for folders share.

One command opens such a folder, which decrypts and shows its files at once, and one
closes it. So there is no drive to unlock first, and nothing between locked and mounted.

An engine says how to read, open and close its kind of folder (:class:`FolderTarget`),
and :class:`FolderEngine` does the rest. Nothing here takes root.
"""

import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from tenacity import Retrying, retry_if_result, stop_after_attempt, wait_fixed

from nbkp.config import CredentialId, Volume
from nbkp.credentials import CredentialError, CredentialFn
from nbkp.fsprotocol import NEAREST_DIR_SEARCHABLE_SCRIPT
from nbkp.mountengine.capabilities import MountCapabilities, MountToolCapabilities
from nbkp.mountengine.comparison import DriveField, FieldCheck, same
from nbkp.mountengine.errors import DeviceProbeError
from nbkp.mountengine.observation import MountObservation
from nbkp.mountengine.restore import FoundState, UmountGoal
from nbkp.mountengine.results import (
    LifecycleFailure,
    LifecycleStep,
    MountFailureKind,
    MountResult,
    UmountFailureKind,
    UmountResult,
    missing_local_tool,
)
from nbkp.remote.dispatch import VolumeCommandRunner
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.remote.errors import describe_error, ssh_connection_errors

COMMAND_NOT_FOUND = 127
"""What a shell exits with for a program that is not installed."""

# What was just written to the volume can still be open for a moment. Something the user
# left open does not go away, and is reported.
_BUSY_ATTEMPTS = 5
_BUSY_DELAY_S = 2.0

_ENCRYPTED = "encrypted"


class RunFn(Protocol):
    """Runs a command on the host of a volume."""

    def __call__(
        self,
        cmd: list[str],
        *,
        stdin: str | None = None,
        idempotent: bool = False,
    ) -> subprocess.CompletedProcess[str]:
        """Run *cmd* as :class:`~nbkp.remote.dispatch.VolumeCommandRunner` does."""
        ...


@dataclass(frozen=True)
class FolderState:
    """What an encrypted folder is found to be."""

    present: bool
    """Whether it is there, and encrypted by the tool of the engine."""
    opened_at: str | None = None
    """Where its decrypted files show, ``None`` while it is closed. It is the path of
    the config as that writes it, when they show there."""
    is_half_closed: bool = False
    """Whether it was closed while a program had a file open, which stays readable."""


class FolderTarget(Protocol):
    """What tells one kind of encrypted folder from another."""

    @property
    def tool(self) -> str:
        """Return the name of the program that opens it."""
        ...

    @property
    def folder(self) -> str:
        """Return the path of the folder with the encrypted files."""
        ...

    @property
    def path(self) -> str:
        """Return where the decrypted files are to show."""
        ...

    @property
    def passphrase_id(self) -> CredentialId:
        """Return the id of its passphrase."""
        ...

    @property
    def open_command(self) -> list[str]:
        """Return what opens it, with its passphrase on stdin."""
        ...

    def build_close_command(self, opened_at: str) -> list[str]:
        """Return what closes it, where its files show."""
        ...

    def read(self, run: RunFn) -> FolderState:
        """
        Return its state, without opening it.

        Raises :class:`DeviceProbeError` when it cannot be read.
        """
        ...

    def is_wrong_passphrase(self, result: subprocess.CompletedProcess[str]) -> bool:
        """Return whether opening it failed on the passphrase alone."""
        ...

    def is_busy(self, result: subprocess.CompletedProcess[str]) -> bool:
        """Return whether closing it failed on a file that is open."""
        ...

    def lacks_tools(self, tools: MountToolCapabilities) -> bool:
        """Return whether *tools* say that the host cannot read or open it."""
        ...


@dataclass(frozen=True)
class FolderEngine:
    """Opens and closes the folder of a volume."""

    target_of: Callable[[Volume], FolderTarget]
    """Return the folder of a volume, whose ``path`` only the volume knows."""
    sleep: Callable[[float], None] = time.sleep
    """Paces the attempts at closing a folder that is busy."""

    @property
    def encrypted(self) -> bool:
        """Return whether the volume is unlocked first, as such a folder always is."""
        return True

    def mount(
        self,
        volume: Volume,
        resolved_endpoints: ResolvedEndpoints,
        passphrase_fn: CredentialFn,
        *,
        on_found: Callable[[FoundState], None],
        run: VolumeCommandRunner,
    ) -> MountResult:
        """Open the folder, doing nothing to one that is open already."""
        target = self.target_of(volume)
        answered = False
        bound = _bind(volume, resolved_endpoints, run)

        def noting_answers(
            cmd: list[str],
            *,
            stdin: str | None = None,
            idempotent: bool = False,
        ) -> subprocess.CompletedProcess[str]:
            nonlocal answered
            result = bound(cmd, stdin=stdin, idempotent=idempotent)
            answered = True
            return result

        try:
            return self._mount(volume, target, passphrase_fn, on_found, noting_answers)
        except DeviceProbeError as e:
            return _failed_mount(
                volume,
                MountFailureKind.TOOL_NOT_AVAILABLE
                if e.returncode == COMMAND_NOT_FOUND
                else MountFailureKind.PROBE_FAILED,
                _probe_failure(target, e),
            )
        except ssh_connection_errors() as e:
            tool = missing_local_tool(volume, e)
            return _failed_mount(
                volume,
                MountFailureKind.TOOL_NOT_AVAILABLE
                if tool is not None
                else MountFailureKind.UNREACHABLE,
                _connection_failure(target, tool, e),
                host_answered=answered or tool is not None,
            )

    def _mount(
        self,
        volume: Volume,
        target: FolderTarget,
        passphrase_fn: CredentialFn,
        on_found: Callable[[FoundState], None],
        run: RunFn,
    ) -> MountResult:
        state = target.read(run)
        if not state.present:
            return _absent(volume, target.folder, _read_barrier(target, run))
        is_open = state.opened_at is not None
        on_found(FoundState(unlocked=is_open, mounted=is_open))
        if state.opened_at is not None:
            return _opened(target, volume, state.opened_at)
        try:
            passphrase = passphrase_fn(target.passphrase_id)
        except CredentialError as e:
            return _closed(
                volume,
                MountFailureKind.PASSPHRASE_NOT_AVAILABLE,
                LifecycleFailure(
                    passphrase_id=target.passphrase_id,
                    credential_error=e,
                ),
            )
        result = run(target.open_command, stdin=passphrase.get_secret_value())
        if result.returncode == 0:
            return _opened(target, volume, target.path)
        is_locked_out = target.is_wrong_passphrase(result)
        return _closed(
            volume,
            MountFailureKind.TOOL_NOT_AVAILABLE
            if result.returncode == COMMAND_NOT_FOUND
            else MountFailureKind.UNLOCK_FAILED
            if is_locked_out
            else MountFailureKind.MOUNT_FAILED,
            _step_failure(
                target,
                LifecycleStep.UNLOCK if is_locked_out else LifecycleStep.MOUNT,
                result,
            ),
        )

    def umount(
        self,
        volume: Volume,
        resolved_endpoints: ResolvedEndpoints,
        *,
        goal: UmountGoal,
        run: VolumeCommandRunner,
    ) -> UmountResult:
        """Close the folder, if *goal* asks to unmount it."""
        target = self.target_of(volume)
        done = UmountResult(volume.slug, success=True, kept=goal.kept)
        if not goal.unmount:
            return done
        bound = _bind(volume, resolved_endpoints, run)
        try:
            # Also of a folder whose drive was pulled out: what shows its files is still
            # there.
            state = target.read(bound)
            if state.opened_at is None and not state.is_half_closed:
                return done
            result = self._close(target, state.opened_at or target.path, bound)
            return (
                done
                if result.returncode == 0
                else UmountResult(
                    volume.slug,
                    success=False,
                    failure_reason=UmountFailureKind.TOOL_NOT_AVAILABLE
                    if result.returncode == COMMAND_NOT_FOUND
                    else UmountFailureKind.UNMOUNT_FAILED,
                    failure=_step_failure(target, LifecycleStep.UMOUNT, result),
                )
            )
        except DeviceProbeError as e:
            return UmountResult(
                volume.slug,
                success=False,
                failure_reason=UmountFailureKind.TOOL_NOT_AVAILABLE
                if e.returncode == COMMAND_NOT_FOUND
                else UmountFailureKind.PROBE_FAILED,
                failure=_probe_failure(target, e),
            )
        except ssh_connection_errors() as e:
            tool = missing_local_tool(volume, e)
            return UmountResult(
                volume.slug,
                success=False,
                failure_reason=UmountFailureKind.TOOL_NOT_AVAILABLE
                if tool is not None
                else UmountFailureKind.UNREACHABLE,
                failure=_connection_failure(target, tool, e),
            )

    def _close(
        self,
        target: FolderTarget,
        opened_at: str,
        run: RunFn,
    ) -> subprocess.CompletedProcess[str]:
        attempts = Retrying(
            stop=stop_after_attempt(_BUSY_ATTEMPTS),
            wait=wait_fixed(_BUSY_DELAY_S),
            retry=retry_if_result(target.is_busy),
            retry_error_callback=lambda state: (
                state.outcome.result() if state.outcome is not None else None
            ),
            sleep=self.sleep,
        )
        return attempts(lambda: run(target.build_close_command(opened_at)))

    def check(
        self,
        volume: Volume,
        resolved_endpoints: ResolvedEndpoints,
        *,
        tools: MountToolCapabilities | None,
        observation: MountObservation | None,
        run: VolumeCommandRunner,
    ) -> MountCapabilities:
        """Read the state of the folder, unknown when the host lacks the *tools*."""
        target = self.target_of(volume)
        state = (
            observation
            if observation is not None
            else MountObservation()
            if tools is not None and target.lacks_tools(tools)
            else _observe(target, _bind(volume, resolved_endpoints, run))
        )
        return MountCapabilities(
            device_present=state.device_present,
            unlocked=state.unlocked,
            mounted=state.mounted,
            effective_path=state.effective_path,
            mount_failure_reason=state.mount_failure_reason,
        )

    def compare(
        self,
        volume: Volume,
        resolved_endpoints: ResolvedEndpoints,
        *,
        run: VolumeCommandRunner,
    ) -> tuple[FieldCheck, ...] | None:
        """Return that the folder is there and encrypted, ``None`` when it is not."""
        target = self.target_of(volume)
        state = target.read(_bind(volume, resolved_endpoints, run))
        folder = target.folder
        return (
            (
                same(DriveField.FOLDER, folder, folder),
                # What is there is the work of that tool, which does nothing else.
                same(DriveField.ENCRYPTION, _ENCRYPTED, _ENCRYPTED),
            )
            if state.present
            else None
        )

    def effective_path(
        self,
        volume: Volume,
        resolved_endpoints: ResolvedEndpoints,
        *,
        run: VolumeCommandRunner,
    ) -> str | None:
        """Return the path that the config gives, which it always does."""
        _ = resolved_endpoints, run
        return self.target_of(volume).path


def _bind(
    volume: Volume,
    resolved_endpoints: ResolvedEndpoints,
    run: VolumeCommandRunner,
) -> RunFn:
    """Return what runs a command on the host of *volume*."""

    def bound(
        cmd: list[str],
        *,
        stdin: str | None = None,
        idempotent: bool = False,
    ) -> subprocess.CompletedProcess[str]:
        return run(
            cmd,
            volume,
            resolved_endpoints,
            stdin=stdin,
            idempotent=idempotent,
        )

    return bound


def _failed_mount(
    volume: Volume,
    reason: MountFailureKind,
    failure: LifecycleFailure,
    *,
    host_answered: bool = True,
) -> MountResult:
    return MountResult(
        volume.slug,
        success=False,
        failure_reason=reason,
        failure=failure,
        host_answered=host_answered,
    )


def _closed(
    volume: Volume,
    reason: MountFailureKind,
    failure: LifecycleFailure,
) -> MountResult:
    """Return the failure of a volume whose folder is there, and stays closed."""
    return MountResult(
        volume.slug,
        success=False,
        failure_reason=reason,
        failure=failure,
        device_present=True,
        unlocked=False,
        mounted=False,
    )


def _absent(
    volume: Volume,
    folder: str,
    unreadable: LifecycleFailure | None,
) -> MountResult:
    """Return the failure of a volume whose *folder* is not there, or not to be told."""
    return MountResult(
        volume.slug,
        success=False,
        failure_reason=MountFailureKind.IMAGE_UNREADABLE
        if unreadable is not None
        else MountFailureKind.DEVICE_NOT_PRESENT,
        failure=unreadable or LifecycleFailure(folder=folder),
        device_present=None if unreadable is not None else False,
    )


def _opened(target: FolderTarget, volume: Volume, opened_at: str) -> MountResult:
    is_elsewhere = opened_at != target.path
    return MountResult(
        volume.slug,
        success=not is_elsewhere,
        failure_reason=MountFailureKind.MOUNTED_ELSEWHERE if is_elsewhere else None,
        failure=LifecycleFailure(mounted_at=opened_at) if is_elsewhere else None,
        device_present=True,
        unlocked=True,
        mounted=True,
        effective_path=opened_at,
    )


def _read_barrier(target: FolderTarget, run: RunFn) -> LifecycleFailure | None:
    """Return what hides whether the folder is there, ``None`` when nothing does."""
    nearest = run(
        ["sh", "-c", NEAREST_DIR_SEARCHABLE_SCRIPT, "sh", target.folder],
        idempotent=True,
    )
    return (
        LifecycleFailure(
            folder=target.folder,
            directory=nearest.stderr.strip() or None,
        )
        if nearest.returncode != 0
        else None
    )


def _observe(target: FolderTarget, run: RunFn) -> MountObservation:
    try:
        state = target.read(run)
        if not state.present and _read_barrier(target, run) is not None:
            return MountObservation(
                mount_failure_reason=MountFailureKind.IMAGE_UNREADABLE,
            )
    except DeviceProbeError:
        return MountObservation()
    is_open = state.opened_at is not None
    return MountObservation(
        device_present=state.present,
        unlocked=is_open or state.is_half_closed,
        mounted=is_open,
        effective_path=state.opened_at,
        mount_failure_reason=MountFailureKind.MOUNTED_ELSEWHERE
        if state.present and is_open and state.opened_at != target.path
        else None,
    )


def _step_failure(
    target: FolderTarget,
    step: LifecycleStep,
    result: subprocess.CompletedProcess[str],
) -> LifecycleFailure:
    return LifecycleFailure(
        step=step,
        exit_code=result.returncode,
        message=result.stderr.strip() or result.stdout.strip(),
        tool=target.tool if result.returncode == COMMAND_NOT_FOUND else None,
    )


def _probe_failure(target: FolderTarget, error: DeviceProbeError) -> LifecycleFailure:
    return LifecycleFailure(
        command=error.command,
        exit_code=error.returncode,
        message=error.stderr,
        tool=target.tool if error.returncode == COMMAND_NOT_FOUND else None,
    )


def _connection_failure(
    target: FolderTarget,
    tool: str | None,
    error: BaseException,
) -> LifecycleFailure:
    return (
        LifecycleFailure(tool=target.tool, command=tool)
        if tool is not None
        else LifecycleFailure(message=describe_error(error))
    )
