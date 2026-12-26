"""Tests for nbkp.disks.restore: what to undo, from the state a volume was found in."""

import pytest

from nbkp.config import UmountPolicy
from nbkp.disks.restore import (
    UMOUNT_AND_LOCK,
    FoundState,
    KeepReason,
    UmountGoal,
    plan_umount,
)

_LOCKED = FoundState(unlocked=False, mounted=False)
_UNLOCKED = FoundState(unlocked=True, mounted=False)
_MOUNTED = FoundState(unlocked=True, mounted=True)
_STATES = [None, _LOCKED, _UNLOCKED, _MOUNTED]


@pytest.mark.parametrize(
    ("found", "goal"),
    [
        (_LOCKED, UMOUNT_AND_LOCK),
        (
            _UNLOCKED,
            UmountGoal(unmount=True, lock=False, kept=KeepReason.FOUND_UNLOCKED),
        ),
        (
            _MOUNTED,
            UmountGoal(unmount=False, lock=False, kept=KeepReason.FOUND_MOUNTED),
        ),
        (None, UmountGoal(unmount=False, lock=False, kept=KeepReason.NOT_TOUCHED)),
    ],
)
def test_restore_undoes_only_what_nbkp_did(
    found: FoundState | None,
    goal: UmountGoal,
) -> None:
    assert plan_umount(UmountPolicy.RESTORE, found) == goal


@pytest.mark.parametrize("found", _STATES)
def test_always_undoes_everything(found: FoundState | None) -> None:
    assert plan_umount(UmountPolicy.ALWAYS, found) == UMOUNT_AND_LOCK


@pytest.mark.parametrize("found", _STATES)
def test_never_undoes_nothing(found: FoundState | None) -> None:
    goal = plan_umount(UmountPolicy.NEVER, found)
    assert (goal.unmount, goal.lock) == (False, False)
    assert goal.kept is KeepReason.UMOUNT_NEVER
