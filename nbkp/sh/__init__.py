"""Generate a standalone bash script from nbkp config (see :mod:`nbkp.sh.script`)."""

from nbkp.sh.mountpoints import DiscoveredMountpoints, discover_mountpoints
from nbkp.sh.script import ScriptOptions, VolumeWithoutPathError, generate_script

__all__ = [
    "DiscoveredMountpoints",
    "ScriptOptions",
    "VolumeWithoutPathError",
    "discover_mountpoints",
    "generate_script",
]
