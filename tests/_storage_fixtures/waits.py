"""Mounts what is not there without the seconds that nbkp gives udisks to find it."""

import time

from nbkp.config import Config, UdisksMountConfig, VolumeSlug
from nbkp.credentials import CredentialFn
from nbkp.mountengine.results import MountResult
from nbkp.mountengine.udisks.lifecycle import mount_volume
from nbkp.remote.resolution import resolve_all_endpoints


def mount_impatiently(
    config: Config,
    slug: VolumeSlug,
    passphrase_fn: CredentialFn,
) -> MountResult:
    """
    Mount a volume of *config*, trying as often as nbkp does but ten times as fast.

    For a test of something that will never be there: nbkp spends 10 s looking for it.
    """
    volume = config.volumes[slug]
    assert isinstance(volume.mount, UdisksMountConfig)
    return mount_volume(
        volume,
        volume.mount,
        resolve_all_endpoints(config),
        passphrase_fn,
        sleep=lambda seconds: time.sleep(seconds / 10),
    )
