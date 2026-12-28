"""
What can go wrong with a drive, how nbkp should take it, and how it is put right.

A fault is something that happens to a working setup. An unusual layout is not one: it
is valid, and has to work.
"""

import shlex
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from nbkp.chaos.lab import Lab, LabError, Reaction
from nbkp.chaos.layouts import DRIVE, PASSPHRASE, Layout
from nbkp.preflight import VolumeErrorKind
from nbkp.remote.testkit.docker import ssh_run
from nbkp.remote.testkit.throwaway import (
    attach_disk,
    clone_disk,
    detach_disk,
    detach_disk_after_transfer,
    is_attached,
    remove_disk,
    run_as_root,
)
from nbkp.sync import SyncFailureKind, SyncOutcome

_CLONE = f"{DRIVE}-clone"
_FILLER = "filler"


@dataclass(frozen=True)
class Expectation:
    """How nbkp should take a backup."""

    outcome: SyncOutcome | None
    """How it should end; ``None`` when it should not even start."""
    reason: VolumeErrorKind | SyncFailureKind | None = None
    """What nbkp should say of it, ``None`` for a backup that succeeds."""

    def is_met_by(self, reaction: Reaction) -> bool:
        """Whether nbkp did what it should, for the right reason."""
        said_so = (
            not reaction.reasons
            if self.reason is None
            else self.reason in reaction.reasons
        )
        return reaction.outcome is self.outcome and said_so


SUCCEEDS = Expectation(SyncOutcome.SUCCESS)


@dataclass(frozen=True)
class Fault:
    """One thing that goes wrong."""

    what: str
    """What happens, for the person who runs it."""
    expected: Expectation
    cause: Callable[[Lab], object]
    repair: Callable[[Lab], object]
    needs_encryption: bool = False

    def applies_to(self, layout: Layout) -> bool:
        """Whether it can happen to a drive with *layout*."""
        return layout.is_encrypted or not self.needs_encryption


@dataclass(frozen=True)
class Verdict:
    """How nbkp took a backup, and whether it should have."""

    expected: Expectation
    reaction: Reaction
    passed: bool


def verify(lab: Lab, name: str | None) -> Verdict:
    """
    Run a backup, and return whether nbkp took the fault *name* as it should.

    Without a fault, the backup should succeed, and hold what was to be copied.
    """
    expected = _expected(lab, name)
    reaction = lab.backup()
    passed = expected.is_met_by(reaction)
    if expected is SUCCEEDS:
        passed = passed and lab.is_backed_up()
    return Verdict(expected, reaction, passed)


def _expected(lab: Lab, name: str | None) -> Expectation:
    if name is None:
        return SUCCEEDS
    # It struck during an earlier backup: since then, the drive is just not there.
    elif name == "pull-out" and not is_attached(lab.endpoint, lab.disk):
        return FAULTS["unplug"].expected
    else:
        return FAULTS[name].expected


def _plug_in(lab: Lab) -> None:
    # Also when it is still plugged in, as for a cable that was not pulled yet.
    detach_disk(lab.endpoint, DRIVE)
    attach_disk(lab.endpoint, DRIVE)


def _clone(lab: Lab) -> None:
    clone_disk(lab.endpoint, DRIVE, _CLONE)
    attach_disk(lab.endpoint, _CLONE)


def _remove_clone(lab: Lab) -> None:
    remove_disk(lab.endpoint, _CLONE)
    # The link of the UUID may have gone to the clone.
    _plug_in(lab)


def _fill(lab: Lab) -> None:
    with lab.mounted_drive() as (_, root):
        # It ends with an error, when there is no space left.
        dd = ["dd", "if=/dev/zero", f"of={root}/{_FILLER}", "bs=64K", "conv=fsync"]
        ssh_run(lab.endpoint, dd, check=False)


def _make_room(lab: Lab) -> None:
    with lab.mounted_drive() as (_, root):
        ssh_run(lab.endpoint, ["rm", "-f", f"{root}/{_FILLER}"])


def _relabel(lab: Lab, label: str) -> None:
    disk = shlex.quote(lab.disk)
    script = f"sgdisk --change-name=1:{shlex.quote(label)} {disk} && udevadm settle"
    done = run_as_root(lab.endpoint, script)
    if done.returncode != 0:
        raise LabError(done.stderr)


FAULTS: Mapping[str, Fault] = {
    "unplug": Fault(
        "The drive is not there when the backup starts.",
        Expectation(SyncOutcome.SKIPPED, VolumeErrorKind.DEVICE_NOT_PRESENT),
        lambda lab: detach_disk(lab.endpoint, DRIVE),
        _plug_in,
    ),
    "pull-out": Fault(
        "The cable is pulled when the next backup has just finished its transfer.",
        Expectation(SyncOutcome.FAILED, SyncFailureKind.SNAPSHOT),
        lambda lab: detach_disk_after_transfer(lab.endpoint, DRIVE),
        _plug_in,
    ),
    "fill": Fault(
        "Something else fills the drive.",
        Expectation(SyncOutcome.FAILED, SyncFailureKind.RSYNC),
        _fill,
        _make_room,
    ),
    "relabel": Fault(
        "The drive does not have the label that the config says, as another one would.",
        Expectation(None, VolumeErrorKind.DRIVE_MISMATCH),
        lambda lab: _relabel(lab, "another-drive"),
        lambda lab: _relabel(lab, DRIVE),
    ),
    "clone": Fault(
        "A copy of the drive is plugged in too, with the same UUIDs.",
        Expectation(None, VolumeErrorKind.DRIVE_MISMATCH),
        _clone,
        _remove_clone,
    ),
    "change-passphrase": Fault(
        "The passphrase that nbkp is given is not the drive's.",
        Expectation(None, VolumeErrorKind.UNLOCK_FAILED),
        lambda lab: lab.change_passphrase("not this one"),
        lambda lab: lab.change_passphrase(PASSPHRASE),
        needs_encryption=True,
    ),
}
"""Each fault, by the name of the command that causes it."""
