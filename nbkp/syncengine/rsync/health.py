"""Checking that a volume's host has an rsync the engine can use."""

import re

from nbkp.config import Volume
from nbkp.remote.dispatch import VolumeCommandRunner, run_on_volume
from nbkp.remote.endpoints import ResolvedEndpoints

# The first one with --info, which shows the progress of a run.
_MIN_RSYNC_VERSION = (3, 1, 0)

_GNU_RSYNC_RE = re.compile(r"rsync\s+version\s+(\d+)\.(\d+)\.(\d+)")


def parse_rsync_version(output: str) -> tuple[int, ...]:
    """
    Extract version tuple from ``rsync --version`` output.

    GNU rsync:  ``rsync  version 3.2.7  protocol version 31``
    openrsync:  ``openrsync: protocol version 29``

    Returns ``(0, 0, 0)`` for openrsync or unparseable output.
    """
    m = _GNU_RSYNC_RE.search(output) if "openrsync" not in output else None
    return (int(m.group(1)), int(m.group(2)), int(m.group(3))) if m else (0, 0, 0)


def check_rsync_version(
    volume: Volume,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner = run_on_volume,
) -> bool:
    """
    Return whether *volume*'s host has rsync 3.1.0 or later.

    openrsync, and output :func:`parse_rsync_version` cannot parse, count as too old.
    """
    result = run(["rsync", "--version"], volume, resolved_endpoints, idempotent=True)
    return (
        result.returncode == 0
        and parse_rsync_version(result.stdout) >= _MIN_RSYNC_VERSION
    )
