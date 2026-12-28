"""The udisks engine, as the callers of every mount engine see it."""

from collections.abc import Callable
from dataclasses import dataclass

from nbkp.config import UdisksMountConfig, Volume
from nbkp.credentials import CredentialFn
from nbkp.mountengine.capabilities import MountCapabilities, MountToolCapabilities
from nbkp.mountengine.comparison import FieldCheck
from nbkp.mountengine.observation import MountObservation
from nbkp.mountengine.restore import FoundState, UmountGoal
from nbkp.mountengine.results import (
    LifecycleFailure,
    MountFailureKind,
    MountResult,
    UmountResult,
)
from nbkp.mountengine.udisks.checks import check_mount_capabilities
from nbkp.mountengine.udisks.detection import resolve_effective_path
from nbkp.mountengine.udisks.drive import check_drive
from nbkp.mountengine.udisks.lifecycle import mount_volume, umount_volume
from nbkp.remote.dispatch import VolumeCommandRunner
from nbkp.remote.endpoints import ResolvedEndpoints


@dataclass(frozen=True)
class UdisksEngine:
    """Mounts a drive or disk image of a Linux host, unlocking it first."""

    config: UdisksMountConfig

    @property
    def encrypted(self) -> bool:
        """Return whether the drive is unlocked before it is mounted."""
        return self.config.encryption is not None

    def mount(
        self,
        volume: Volume,
        resolved_endpoints: ResolvedEndpoints,
        passphrase_fn: CredentialFn,
        *,
        on_found: Callable[[FoundState], None],
        run: VolumeCommandRunner,
    ) -> MountResult:
        """Unlock and mount the drive (see :func:`mount_volume`)."""
        if not self.config.is_set_up:
            return MountResult(
                volume.slug,
                success=False,
                failure_reason=MountFailureKind.DRIVE_NOT_SET_UP,
                failure=LifecycleFailure(),
                device_present=False,
            )
        return mount_volume(
            volume,
            self.config,
            resolved_endpoints,
            passphrase_fn,
            on_found=on_found,
            run=run,
        )

    def umount(
        self,
        volume: Volume,
        resolved_endpoints: ResolvedEndpoints,
        *,
        goal: UmountGoal,
        run: VolumeCommandRunner,
    ) -> UmountResult:
        """Unmount and lock the drive (see :func:`umount_volume`)."""
        if not self.config.is_set_up:
            return UmountResult(volume.slug, success=True, kept=goal.kept)
        return umount_volume(
            volume,
            self.config,
            resolved_endpoints,
            goal=goal,
            run=run,
        )

    def check(
        self,
        volume: Volume,
        resolved_endpoints: ResolvedEndpoints,
        *,
        tools: MountToolCapabilities | None,
        observation: MountObservation | None,
        run: VolumeCommandRunner,
    ) -> MountCapabilities:
        """Read the drive's state and its fstab entry."""
        if not self.config.is_set_up:
            return MountCapabilities(
                device_present=False,
                mount_failure_reason=MountFailureKind.DRIVE_NOT_SET_UP,
            )
        return check_mount_capabilities(
            volume,
            self.config,
            tools,
            resolved_endpoints,
            observation,
            run=run,
        )

    def compare(
        self,
        volume: Volume,
        resolved_endpoints: ResolvedEndpoints,
        *,
        run: VolumeCommandRunner,
    ) -> tuple[FieldCheck, ...] | None:
        """Compare the drive with the config (see :func:`check_drive`)."""
        return (
            check_drive(volume, self.config, resolved_endpoints, run=run)
            if self.config.is_set_up
            else None
        )

    def effective_path(
        self,
        volume: Volume,
        resolved_endpoints: ResolvedEndpoints,
        *,
        run: VolumeCommandRunner,
    ) -> str | None:
        """Return the declared path, else where udisks mounted the drive."""
        return resolve_effective_path(volume, self.config, resolved_endpoints, run=run)
