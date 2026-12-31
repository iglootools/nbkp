"""
Compacting a disk image: giving the space of deleted files back to its drive.

See "Compacting disk images" in docs/internals.md.
"""

import re
import time
from collections.abc import Callable

from nbkp.config import DiskImageMountConfig
from nbkp.credentials import CredentialError, CredentialFn
from nbkp.mountengine.errors import DeviceProbeError
from nbkp.mountengine.macos import (
    CHANGE_TIMEOUT_S,
    NO_PASSPHRASE,
    RunFn,
    probe_failure,
    same_place,
    step_failure,
)
from nbkp.mountengine.macos_images import find_attached_image
from nbkp.mountengine.results import (
    CompactFailureKind,
    CompactResult,
    LifecycleFailure,
    LifecycleStep,
)

_ON_BATTERY = "'Battery Power'"
_REFUSED = "authentication error"
_RECLAIMED = re.compile(r"^Reclaimed (.+?) out of ", re.MULTILINE)

# macOS holds on to an image for about a second after its compaction was killed, and
# refuses to attach it meanwhile.
_RELEASE_DELAY_S = 2.0


def find_obstacle(config: DiskImageMountConfig, run: RunFn) -> CompactResult | None:
    """Return why the image cannot be compacted now, ``None`` when it can."""
    if not config.is_compactable:
        return _failed(config, CompactFailureKind.NOT_COMPACTABLE)
    if run(["test", "-e", config.image]).returncode != 0:
        return _failed(config, CompactFailureKind.IMAGE_NOT_FOUND)
    try:
        attached = find_attached_image(
            lambda image: same_place(image.path, config.image),
            run,
        )
    except DeviceProbeError as e:
        failure = probe_failure(e)
        return _failed(
            config,
            CompactFailureKind.PROBE_FAILED
            if failure.tool is None
            else CompactFailureKind.TOOL_NOT_AVAILABLE,
            failure,
        )
    if attached is not None:
        return _failed(config, CompactFailureKind.ATTACHED)
    return (
        _failed(config, CompactFailureKind.ON_BATTERY)
        if _ON_BATTERY in run(["pmset", "-g", "ps"]).stdout
        else None
    )


def compact_image(
    config: DiskImageMountConfig,
    passphrase_fn: CredentialFn,
    run: RunFn,
    *,
    timeout_s: int = CHANGE_TIMEOUT_S,
    sleep: Callable[[float], None] = time.sleep,
) -> CompactResult:
    """
    Compact the image, unless it is in use or something else is in the way.

    A failure is a result, and leaves the image as good as it was.
    """
    obstacle = find_obstacle(config, run)
    if obstacle is not None:
        return obstacle
    try:
        passphrase = (
            passphrase_fn(config.passphrase_id).get_secret_value()
            if config.passphrase_id is not None
            else NO_PASSPHRASE
        )
    except CredentialError as e:
        return _failed(
            config,
            CompactFailureKind.PASSPHRASE_NOT_AVAILABLE,
            LifecycleFailure(passphrase_id=config.passphrase_id, credential_error=e),
        )
    # hdiutil refuses an attached image too, so one attached since is safe.
    command = ["hdiutil", "compact", "-stdinpass", config.image]
    result = run(command, stdin=passphrase, timeout_s=timeout_s)
    if result.returncode == 0:
        found = _RECLAIMED.search(result.stdout)
        return CompactResult(
            config.image,
            reclaimed=found.group(1) if found is not None else None,
        )
    failure = step_failure(LifecycleStep.COMPACT, command, result)
    if failure.timed_out is True:
        sleep(_RELEASE_DELAY_S)
    return _refused(config, failure)


def _refused(config: DiskImageMountConfig, failure: LifecycleFailure) -> CompactResult:
    """Return the failure of the command, told apart by what it takes to fix it."""
    match _REFUSED in (failure.message or "").lower(), config.passphrase_id:
        case True, None:
            return _failed(
                config,
                CompactFailureKind.PASSPHRASE_ID_MISSING,
                LifecycleFailure(passphrase_key="passphrase-id"),  # noqa: S106 -- a key
            )
        case True, _:
            return _failed(config, CompactFailureKind.PASSPHRASE_REFUSED, failure)
        case _ if failure.tool is not None:
            return _failed(config, CompactFailureKind.TOOL_NOT_AVAILABLE, failure)
        case _:
            return _failed(config, CompactFailureKind.COMPACT_FAILED, failure)


def _failed(
    config: DiskImageMountConfig,
    reason: CompactFailureKind,
    failure: LifecycleFailure | None = None,
) -> CompactResult:
    return CompactResult(
        config.image,
        failure_reason=reason,
        failure=failure
        if failure is not None
        else LifecycleFailure(image=config.image),
    )
