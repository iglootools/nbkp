"""Which engine mounts a volume."""

from nbkp.config import MountConfig
from nbkp.mountengine.engine import MountEngine
from nbkp.mountengine.udisks.engine import UdisksEngine


def engine_of(mount: MountConfig) -> MountEngine:
    """Return the engine that mounts a volume configured as *mount*."""
    return UdisksEngine(mount)
