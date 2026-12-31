"""What a host needs to open the folders that gocryptfs encrypts."""

import shutil

from nbkp.config import Volume
from nbkp.mountengine.capabilities import MountToolCapabilities
from nbkp.mountengine.folder_create import GOCRYPTFS
from nbkp.remote.dispatch import (
    VolumeCommandRunner,
    WhichFn,
    check_command_available,
    run_on_volume,
)
from nbkp.remote.endpoints import ResolvedEndpoints

FUSERMOUNTS = ("fusermount3", "fusermount")
"""What unmounts for a normal user: of FUSE 3 and, on an older system, of FUSE 2."""


def probe_gocryptfs_tools(
    volume: Volume,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner = run_on_volume,
    which: WhichFn = shutil.which,
) -> MountToolCapabilities:
    """Return whether the host of *volume* can open the folders of gocryptfs."""

    def has(command: str) -> bool:
        return check_command_available(
            volume,
            command,
            resolved_endpoints,
            run=run,
            which=which,
        )

    return MountToolCapabilities(
        has_gocryptfs=has(GOCRYPTFS),
        has_fusermount=any(has(command) for command in FUSERMOUNTS),
        has_findmnt=has("findmnt"),
    )
