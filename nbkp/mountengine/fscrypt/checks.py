"""What a host needs to unlock the folders that fscrypt encrypts."""

import shutil

from nbkp.config import Volume
from nbkp.mountengine.capabilities import MountToolCapabilities
from nbkp.mountengine.folder_create import FSCRYPT, FSCRYPT_CONF
from nbkp.remote.dispatch import (
    VolumeCommandRunner,
    WhichFn,
    check_command_available,
    run_on_volume,
)
from nbkp.remote.endpoints import ResolvedEndpoints


def probe_fscrypt_tools(
    volume: Volume,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner = run_on_volume,
    which: WhichFn = shutil.which,
) -> MountToolCapabilities:
    """Return whether the host of *volume* can unlock the folders of fscrypt."""
    has_fscrypt = check_command_available(
        volume,
        FSCRYPT,
        resolved_endpoints,
        run=run,
        which=which,
    )
    return MountToolCapabilities(
        has_fscrypt=has_fscrypt,
        # Without it, fscrypt does nothing at all.
        fscrypt_set_up=run(
            ["test", "-e", FSCRYPT_CONF],
            volume,
            resolved_endpoints,
            idempotent=True,
        ).returncode
        == 0
        if has_fscrypt
        else None,
    )
