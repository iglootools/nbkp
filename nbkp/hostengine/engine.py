"""What a host engine declares."""

from dataclasses import dataclass


@dataclass(frozen=True)
class HostEngine:
    """What is particular to one kind of host."""

    kernel_release: str
    """Shell pattern that what ``uname -r`` prints matches on these hosts alone."""
    keeps_no_permissions: str
    """
    Shell command that succeeds when the filesystem at ``$1`` surely keeps none.

    Hard-link snapshots are then taken without comparing permissions, which would make
    each a full copy. A mistake loses real permissions, so when in doubt, it fails.
    """
