"""Tests for nbkp.mountengine.restore: what to undo, from the state found."""

import pytest

from nbkp.config import UmountPolicy
from nbkp.mountengine.restore import (
    UMOUNT_AND_LOCK,
    FoundState,
    KeepReason,
    UmountGoal,
    found_with_container,
    found_with_image,
    plan_umount,
)

_LOCKED = FoundState(unlocked=False, mounted=False)
_UNLOCKED = FoundState(unlocked=True, mounted=False)
_MOUNTED = FoundState(unlocked=True, mounted=True)
_DETACHED = FoundState(unlocked=False, mounted=False, attached=False)
_UNENCRYPTED = FoundState(unlocked=None, mounted=False)
_DETACHED_UNENCRYPTED = FoundState(unlocked=None, mounted=False, attached=False)
_ATTACHED_UNENCRYPTED = FoundState(unlocked=None, mounted=False, attached=True)
_ATTACHED = FoundState(unlocked=False, mounted=False, attached=True)
_STATES = [None, _LOCKED, _UNLOCKED, _MOUNTED, _DETACHED, _ATTACHED]


@pytest.mark.parametrize(
    ("found", "goal"),
    [
        (_LOCKED, UMOUNT_AND_LOCK),
        (_DETACHED, UMOUNT_AND_LOCK),
        (_UNENCRYPTED, UMOUNT_AND_LOCK),
        (_DETACHED_UNENCRYPTED, UMOUNT_AND_LOCK),
        *(
            (
                attached,
                UmountGoal(
                    unmount=True,
                    lock=True,
                    detach=False,
                    kept=KeepReason.FOUND_ATTACHED,
                ),
            )
            for attached in (_ATTACHED, _ATTACHED_UNENCRYPTED)
        ),
        (
            _UNLOCKED,
            UmountGoal(
                unmount=True,
                lock=False,
                detach=False,
                kept=KeepReason.FOUND_UNLOCKED,
            ),
        ),
        (
            _MOUNTED,
            UmountGoal(
                unmount=False,
                lock=False,
                detach=False,
                kept=KeepReason.FOUND_MOUNTED,
            ),
        ),
        (
            None,
            UmountGoal(
                unmount=False,
                lock=False,
                detach=False,
                kept=KeepReason.NOT_TOUCHED,
            ),
        ),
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
    assert (goal.unmount, goal.lock, goal.detach) == (False, False, False)
    assert goal.kept is KeepReason.UMOUNT_NEVER


@pytest.mark.parametrize(
    ("found", "image_found", "expected"),
    [
        # nbkp attached the image for another volume, so this one was closed too.
        (_ATTACHED, _DETACHED, _DETACHED),
        (_ATTACHED_UNENCRYPTED, _DETACHED, _DETACHED_UNENCRYPTED),
        (_MOUNTED, _DETACHED, _DETACHED),
        # On macOS, attaching an encrypted image is what unlocks it.
        (_UNLOCKED, _LOCKED, _LOCKED),
        (_ATTACHED, _ATTACHED, _ATTACHED),
        (_MOUNTED, _UNLOCKED, _MOUNTED),
    ],
)
def test_a_volume_is_found_as_the_image_it_shares_was(
    found: FoundState,
    image_found: FoundState,
    expected: FoundState,
) -> None:
    assert found_with_image(found, image_found) == expected


@pytest.mark.parametrize(
    ("found", "container_found", "expected"),
    [
        # nbkp unlocked the container for another volume, so this one was locked too.
        (_UNLOCKED, _LOCKED, _LOCKED),
        (_UNLOCKED, _UNLOCKED, _UNLOCKED),
        (_MOUNTED, _UNLOCKED, _MOUNTED),
    ],
)
def test_a_volume_is_found_as_the_container_it_shares_was(
    found: FoundState,
    container_found: FoundState,
    expected: FoundState,
) -> None:
    assert found_with_container(found, container_found) == expected
