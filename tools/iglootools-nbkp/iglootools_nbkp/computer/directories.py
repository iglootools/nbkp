"""The temporary directories of the demo and the tests, and deleting files."""

import os
import shutil
from datetime import UTC, datetime
from pathlib import Path

from iglootools.api import disk_usage

from iglootools_nbkp.computer.found import Found, FoundKind, KeepReason, is_recent

# demo.sh makes the second, and the first is `nbkp-demo`'s.
_DEMO_DIRS = ("nbkp-demo-*", "nbkp-demo.*")
_TEST_DIRS = ("nbkp-test-ssh-*",)


def find_temporary_directories(
    temp_dir: Path,
    now: datetime,
    *,
    is_demo_running: bool,
) -> list[Found]:
    """List the directories a demo or a killed test run left in *temp_dir*."""
    return [
        Found(
            FoundKind.TEMPORARY_DIRECTORY,
            str(path),
            disk_usage(path),
            _keep(path, now, in_use=in_use),
        )
        for patterns, in_use in ((_DEMO_DIRS, is_demo_running), (_TEST_DIRS, False))
        for pattern in patterns
        for path in sorted(temp_dir.glob(pattern))
        # On a shared /tmp, others may have some too.
        if path.is_dir(follow_symlinks=False) and path.stat().st_uid == os.getuid()
    ]


def _keep(path: Path, now: datetime, *, in_use: bool) -> KeepReason | None:
    if in_use:
        return KeepReason.IN_USE
    elif is_recent(datetime.fromtimestamp(path.stat().st_mtime, UTC), now):
        return KeepReason.RECENT
    else:
        return None


def delete_directory(name: str) -> None:
    """Delete the directory at *name* with its contents; raises OSError."""
    shutil.rmtree(name)
