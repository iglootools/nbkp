"""Generate a standalone bash script from nbkp config (see :mod:`nbkp.sh.script`)."""

from nbkp.sh.mountpoints import (
    DiscoveredMountpoints,
    MountpointErrorKind,
    UnresolvedMountpoint,
    discover_mountpoints,
)
from nbkp.sh.script import (
    CommandSyncError,
    ScriptOptions,
    VolumeWithoutPathError,
    generate_script,
)

__all__ = [
    "CommandSyncError",
    "DiscoveredMountpoints",
    "MountpointErrorKind",
    "ScriptOptions",
    "UnresolvedMountpoint",
    "VolumeWithoutPathError",
    "discover_mountpoints",
    "generate_script",
]
