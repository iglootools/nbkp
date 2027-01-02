"""Generate a standalone bash script from nbkp config (see :mod:`nbkp.sh.script`)."""

from nbkp.sh.mountpoints import (
    DiscoveredMountpoints,
    MountpointErrorKind,
    UnresolvedMountpoint,
    discover_mountpoints,
)
from nbkp.sh.places import syncs_left_out
from nbkp.sh.script import (
    ScriptOptions,
    UnsupportedEngineError,
    VolumeWithoutPathError,
    generate_script,
)

__all__ = [
    "DiscoveredMountpoints",
    "MountpointErrorKind",
    "ScriptOptions",
    "UnresolvedMountpoint",
    "UnsupportedEngineError",
    "VolumeWithoutPathError",
    "discover_mountpoints",
    "generate_script",
    "syncs_left_out",
]
