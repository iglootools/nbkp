"""Opening a volume before nbkp does, as somebody at the host would."""

import time

from nbkp.config import Config, LuksEncryptionConfig, UdisksMountConfig
from nbkp.mountengine.udisks.commands import build_unlock_command
from nbkp.mountengine.udisks.device import UuidDevice
from nbkp.mountengine.udisks.image import attach_image
from nbkp.mountengine.udisks.lifecycle import run_udisks
from nbkp.remote.dispatch import run_on_volume
from nbkp.remote.resolution import resolve_all_endpoints


def unlock_image(config: Config, passphrase: str) -> None:
    """
    Attach the image of the volumes of *config*, and unlock it.

    It goes through the engine, which waits until udisks knows what was attached.
    """
    volume = next(iter(config.volumes.values()))
    mount = volume.mount
    assert isinstance(mount, UdisksMountConfig)
    assert isinstance(mount.encryption, LuksEncryptionConfig)
    assert mount.image is not None
    assert mount.device_uuid is not None
    resolved = resolve_all_endpoints(config)
    attach_image(
        volume,
        mount.image,
        resolved,
        run=run_on_volume,
        sleep=time.sleep,
    ).check_returncode()
    run_udisks(
        build_unlock_command(UuidDevice(mount.device_uuid)),
        volume,
        resolved,
        stdin=passphrase,
    ).check_returncode()
