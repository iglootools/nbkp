"""Shared disk fixtures: the LUKS volume ``enc`` and hosts that answer for it."""

import subprocess

from nbkp.config import (
    Config,
    LocalVolume,
    LuksEncryptionConfig,
    UdisksMountConfig,
    UmountPolicy,
    VolumeSlug,
)
from nbkp.disks import UmountResult
from nbkp.mountengine.results import LifecycleFailure, LifecycleStep, UmountFailureKind
from tests.fakes import FakeCommandRunner, completed

UUID = "5941f273-f73c-44c5-a3ef-fae7248db1b6"

LOCK_FAILED = UmountResult(
    VolumeSlug("enc"),
    success=False,
    failure_reason=UmountFailureKind.LOCK_FAILED,
    failure=LifecycleFailure(step=LifecycleStep.LOCK, exit_code=1, message="busy"),
)


def encrypted_volume(
    path: str = "/mnt/enc",
    *,
    umount: UmountPolicy = UmountPolicy.ALWAYS,
) -> LocalVolume:
    """
    Return ``enc``, unmounted and locked after a run whoever mounted it.

    Most tests find it mounted, and check how unmounting it went.
    """
    return LocalVolume(
        slug="enc",
        path=path,
        mount=UdisksMountConfig(
            device_uuid=UUID,
            encryption=LuksEncryptionConfig(passphrase_id="enc"),
            umount=umount,
        ),
    )


def with_encrypted_volume(config: Config) -> Config:
    """Return *config* with ``enc``, a mount-managed volume no sync uses, added."""
    return config.model_copy(
        update={"volumes": {**config.volumes, "enc": encrypted_volume()}},
    )


def locked_drive_host() -> FakeCommandRunner:
    """Script a host where ``enc`` is plugged in and locked; unlocking it succeeds."""
    return (
        FakeCommandRunner()
        .on(
            "lsblk",
            returns=[
                completed(stdout="sdb part\n"),
                completed(stdout=f"sdb part\nluks-{UUID} crypt\n"),
            ],
        )
        .on(
            "findmnt",
            "--source",
            returns=[completed(1), completed(stdout="/dev/mapper/luks-enc /mnt/enc\n")],
        )
    )


def mounted_drive_host(
    lock: subprocess.CompletedProcess[str],
    *,
    path: str = "/mnt/enc",
) -> FakeCommandRunner:
    """
    Script a host where ``enc`` is plugged in, unlocked and mounted at *path*.

    ``udisksctl lock`` answers *lock*.
    """
    return (
        FakeCommandRunner()
        .on("lsblk", returns=completed(stdout=f"sdb part\nluks-{UUID} crypt\n"))
        .on("findmnt", "--source", returns=completed(stdout=f"/dev/sdb1 {path}\n"))
        .on("udisksctl", "lock", returns=lock)
    )


BUSY = completed(1, stderr="busy")
