"""The mount state the lifecycle observed, reused by preflight instead of re-probing."""

from dataclasses import dataclass

from nbkp.config import Config, Volume, VolumeSlug
from nbkp.mountengine.results import MountFailureKind, MountResult


@dataclass(frozen=True)
class MountObservation:
    """
    Pre-computed mount state from mount lifecycle, reusable by preflight.

    Fields mirror the runtime-state subset of ``MountCapabilities``.
    Preflight checks can use these values instead of re-probing device
    presence, unlock, and mount state via SSH.
    """

    device_present: bool | None = None
    attached: bool | None = None
    unlocked: bool | None = None
    mounted: bool | None = None
    cleartext_device: str | None = None
    effective_path: str | None = None
    image_mountpoints: tuple[str, ...] = ()
    mount_failure_reason: MountFailureKind | None = None
    """Specific cause when the lifecycle step failed, for preflight to
    upgrade the generic VOLUME_NOT_MOUNTED to a more actionable error.

    Named as on ``MountCapabilities``, so that the ``MountStatusData`` protocol
    reads both pre-lifecycle and post-lifecycle status objects alike."""


def build_mount_observations(
    mount_results: list[MountResult],
) -> dict[VolumeSlug, MountObservation]:
    """
    Build mount observations from lifecycle results for preflight reuse.

    The lifecycle already records the runtime state it observed on each
    ``MountResult`` (device present, unlocked, mounted, effective path),
    so this is a direct projection — no re-derivation from failure reasons.
    ``UNREACHABLE`` results yield no observation (nothing was learned).
    """
    return {
        result.volume_slug: MountObservation(
            device_present=result.device_present,
            attached=result.attached,
            unlocked=result.unlocked,
            mounted=result.mounted,
            cleartext_device=result.cleartext_device,
            effective_path=result.effective_path,
            mount_failure_reason=result.failure_reason,
        )
        for result in mount_results
        if result.failure_reason is not MountFailureKind.UNREACHABLE
    }


def _discovered_path(vol: Volume, obs: MountObservation | None) -> str | None:
    """Mountpoint discovered for a mount-managed volume that omitted ``path``."""
    return (
        obs.effective_path
        if vol.mount is not None and vol.path is None and obs is not None
        else None
    )


def apply_effective_paths(
    config: Config,
    observations: dict[VolumeSlug, MountObservation],
) -> Config:
    """
    Return a copy of *config* with discovered mount paths filled in.

    For each mount-managed volume whose ``path`` was omitted (Option B,
    discovered mountpoint), substitute the effective path observed during the
    mount lifecycle so that downstream consumers (sentinels, rsync, snapshots,
    preflight) operate on a concrete location.  Volumes with a declared path,
    or whose device was not mounted, are left untouched.
    """
    discovered = {
        slug: path
        for slug, vol in config.volumes.items()
        if (path := _discovered_path(vol, observations.get(slug))) is not None
    }
    return (
        config.model_copy(
            update={
                "volumes": {
                    **config.volumes,
                    **{
                        slug: config.volumes[slug].model_copy(update={"path": path})
                        for slug, path in discovered.items()
                    },
                },
            },
        )
        if discovered
        else config
    )
