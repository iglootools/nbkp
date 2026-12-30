"""
Attaching the disk image of a volume, and detaching it.

Attaching gives the file a loop device, which udisks then unlocks and mounts as it does
a drive. See "Disk images on Linux" in docs/internals.md.
"""

import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum, auto
from functools import partial
from typing import cast

from tenacity import (
    RetryCallState,
    Retrying,
    retry_if_result,
    stop_after_attempt,
    wait_fixed,
)

from nbkp.config import Volume
from nbkp.fsprotocol import NEAREST_DIR_SEARCHABLE_SCRIPT
from nbkp.mountengine.errors import DeviceProbeError
from nbkp.mountengine.readings import read_until
from nbkp.mountengine.udisks.commands import build_attach_command
from nbkp.mountengine.udisks.device import (
    LoopDevice,
    VolumeDevice,
)
from nbkp.remote.dispatch import VolumeCommandRunner
from nbkp.remote.endpoints import ResolvedEndpoints

# sysfs rather than losetup, which Debian keeps out of a normal user's PATH. The link is
# tested first, as readlink -f also resolves one that does not exist. lsblk does not
# show the loop device on an unlocked device as part of it: see partitions.py.
# What show_left_over finds: "A drive pulled out with an image on it attached", in
# docs/internals.md.
_STATE_SCRIPT = """\
loops_on() {
    for file in /sys/block/loop*/loop/backing_file; do
        [ "$(cat "$file" 2>/dev/null)" = "$1" ] || continue
        device=${file#/sys/block/}
        echo "/dev/${device%%/*}"
    done
}
show_held() {
    lsblk -lno TYPE,MOUNTPOINT "$1" 2>/dev/null | sed "s/^/holds /"
    for unlocked in $(lsblk -lnpo TYPE,KNAME "$1" 2>/dev/null | sed -n "s/^crypt *//p")
    do
        for loop in $(loops_on "$unlocked"); do show_held "$loop"; done
    done
}
show_left_over() {
    loop=${2#/dev/loop}
    [ "$loop" != "$2" ] || return 0
    loop=loop${loop%p*}
    file=$(cat "/sys/block/$loop/loop/backing_file" 2>/dev/null)
    [ -n "$file" ] && [ "$file" != "$1" ] && [ ! -e "$file" ] || return 0
    case $1 in *"$file") echo "left-over /dev/$loop"; show_held "/dev/$loop" ;; esac
}
udevadm settle --timeout=10 2>/dev/null
[ ! -e "$2" ] || echo "uuid $(readlink -f "$2")"
if [ -e "$1" ]; then
    echo image
    image=$(readlink -f "$1") || exit 1
else
    directory=$(sh -c "$3" sh "$1" 2>&1) || echo "unsearchable $directory"
    image=$(readlink -m "$1") || exit 1
fi
for device in $(loops_on "$image"); do
    echo "loop $device"
    show_held "$device"
done
[ ! -e "$2" ] || show_left_over "$image" "$(readlink -f "$2")"
"""

# udisks asks the kernel for a free loop device, then takes it. This is another program
# taking it in between, so nothing was attached.
_LOOP_TAKEN = "Device or resource busy"

# About 10 s, as for the udisksctl commands (see "Retries" in docs/internals.md).
_POLL_ATTEMPTS = 20
_POLL_DELAY_S = 0.5


class ImageStateKind(StrEnum):
    """Whether an image is attached, and as the device its config names."""

    MISSING = auto()
    """There is no such file."""
    UNREADABLE = auto()
    """Whether there is one cannot be told."""
    DETACHED = auto()
    ATTACHED = auto()
    MISMATCHED = auto()
    """The configured UUID is on another device, or on none though the image is
    attached."""


@dataclass(frozen=True)
class ImageState:
    """What the host says of an image, and of the UUID it should hold."""

    exists: bool
    loops: tuple[LoopDevice, ...] = ()
    """The loop devices the image is attached to."""
    left_over: tuple[LoopDevice, ...] = ()
    """The one it was attached to when its drive was pulled out."""
    uuid_device: str | None = None
    """The path of the device that has the configured UUID, ``None`` when none has."""
    has_uuid: bool = True
    """Whether the config says which UUID it holds: VeraCrypt volumes have none."""
    in_use: bool = False
    """Whether something in it is mounted or unlocked."""
    mountpoints: tuple[str, ...] = ()
    """Where what it holds is mounted."""
    unsearchable: str | None = None
    """The directory on its path that hides whether it exists, if one does."""

    @property
    def open_loops(self) -> tuple[LoopDevice, ...]:
        """Return the loop devices to detach, also when the image is gone."""
        return (*self.loops, *self.left_over)

    @property
    def is_open(self) -> bool:
        """Return whether the volume of the config is on one of them."""
        return bool(self.open_loops) and (
            not self.has_uuid or self._is_uuid_on(self.open_loops)
        )

    def _is_uuid_on(self, devices: tuple[LoopDevice, ...]) -> bool:
        """Return whether the UUID is on one of *devices*, or on a partition of it."""
        # Such as /dev/loop0p2, on /dev/loop0.
        loops = {loop.path for loop in devices}
        device = self.uuid_device or ""
        disk, _, partition = device.rpartition("p")
        return device in loops or (disk in loops and partition.isdecimal())

    @property
    def kind(self) -> ImageStateKind:
        """Return what the state amounts to."""
        match self:
            case ImageState(unsearchable=str()):
                return ImageStateKind.UNREADABLE
            case ImageState(exists=False):
                return ImageStateKind.MISSING
            case ImageState(loops=(_, *_), has_uuid=False):
                return ImageStateKind.ATTACHED
            case ImageState(loops=(_, *_)) if self._is_uuid_on(self.loops):
                return ImageStateKind.ATTACHED
            case ImageState(loops=(), uuid_device=None):
                return ImageStateKind.DETACHED
            case _:
                return ImageStateKind.MISMATCHED


def read_image_state(
    volume: Volume,
    image: str,
    device: VolumeDevice | None,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner,
) -> ImageState:
    """
    Return whether *image* is attached, and what the link of *device* names, if given.

    *device* is the one that holds the volume, on the image or on a partition of it.

    Raises :class:`DeviceProbeError` when the host cannot tell.
    """
    result = run(
        [
            "sh",
            "-c",
            _STATE_SCRIPT,
            "sh",
            image,
            device.path if device is not None else "",
            NEAREST_DIR_SEARCHABLE_SCRIPT,
        ],
        volume,
        resolved_endpoints,
        idempotent=True,
    )
    if result.returncode != 0:
        raise DeviceProbeError(
            command="readlink",
            returncode=result.returncode,
            stderr=result.stderr.strip(),
        )
    facts = [line.partition(" ")[::2] for line in result.stdout.splitlines()]
    # The type of each device, then its mountpoint if it is mounted.
    held = [value.split(maxsplit=1) for name, value in facts if name == "holds"]
    return ImageState(
        exists=("image", "") in facts,
        loops=tuple(LoopDevice(value) for name, value in facts if name == "loop"),
        left_over=tuple(
            LoopDevice(value) for name, value in facts if name == "left-over"
        ),
        uuid_device=next((value for name, value in facts if name == "uuid"), None),
        has_uuid=device is not None,
        in_use=any(row[0] == "crypt" or len(row) > 1 for row in held),
        mountpoints=tuple(row[1].strip() for row in held if len(row) > 1),
        unsearchable=next(
            (value for name, value in facts if name == "unsearchable"),
            None,
        ),
    )


def attach_image(
    volume: Volume,
    image: str,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner,
    sleep: Callable[[float], None],
) -> subprocess.CompletedProcess[str]:
    """
    Attach *image*, again only when another program took the loop device first.

    Another try after an unclear failure could attach it twice.
    udev may not have linked its UUID yet: :func:`wait_for_image` waits for that.
    """
    return Retrying(
        stop=stop_after_attempt(_POLL_ATTEMPTS),
        wait=wait_fixed(_POLL_DELAY_S),
        retry=retry_if_result(
            lambda result: result.returncode != 0 and _LOOP_TAKEN in result.stderr,
        ),
        retry_error_callback=_last_result,
        sleep=sleep,
    )(partial(run, build_attach_command(image), volume, resolved_endpoints))


def wait_for_image(
    until: Callable[[ImageState], bool],
    volume: Volume,
    image: str,
    device: VolumeDevice | None,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner,
    sleep: Callable[[float], None],
) -> ImageState:
    """Read the state until it satisfies *until*, and return the last one read."""
    return read_until(
        partial(
            read_image_state,
            volume,
            image,
            device,
            resolved_endpoints,
            run=run,
        ),
        until,
        attempts=_POLL_ATTEMPTS,
        delay_s=_POLL_DELAY_S,
        sleep=sleep,
    )


def _last_result(state: RetryCallState) -> subprocess.CompletedProcess[str]:
    """Return what the last attempt to attach returned."""
    assert state.outcome is not None  # noqa: S101 -- set once an attempt has run
    return cast("subprocess.CompletedProcess[str]", state.outcome.result())
