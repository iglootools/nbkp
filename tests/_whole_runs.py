"""Running a whole config, preflight included, with nbkp or the script it generates."""

import os
import subprocess
import sys
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import cast, get_args

from nbkp.backup.pipeline import run_backup
from nbkp.cliwiring.runtime import Runtime
from nbkp.config import Config
from nbkp.config.protocol import SnapshotEngine
from nbkp.lockfile import LOCK_FILE
from nbkp.policy import Strictness
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.sh import ScriptOptions
from nbkp.sync import RunOptions, SyncOutcome
from tests._scripts import script_of

ENGINES = cast("tuple[SnapshotEngine, ...]", get_args(SnapshotEngine))
"""Every snapshot engine, for the tests that each must pass."""

type WholeRun = Callable[[Config, ResolvedEndpoints, Path, datetime], str | None]
"""Runs a config, and returns why its first failing sync failed, or None."""


def run_nbkp(
    config: Config,
    resolved: ResolvedEndpoints,
    tmp_path: Path,
    now: datetime,
) -> str | None:
    outcome = run_backup(
        config,
        RunOptions(
            clock=lambda: now,
            platform=sys.platform,
            resolved_endpoints=resolved,
            strictness=Strictness.IGNORE_NONE,
        ),
        Runtime(environ={"XDG_STATE_HOME": str(tmp_path / "state")}),
        lock_file=tmp_path / LOCK_FILE,
    )
    assert not outcome.pipeline.has_preflight_errors, outcome.pipeline.preflight
    for result in outcome.pipeline.results:
        if result.outcome is not SyncOutcome.SUCCESS:
            return result.output
        assert result.warnings == ()
    return None


def run_script(
    config: Config,
    resolved: ResolvedEndpoints,
    tmp_path: Path,
    now: datetime,
) -> str | None:
    script = tmp_path / "backup.sh"
    script.write_text(
        script_of(
            config,
            ScriptOptions(platform=sys.platform, config_path="test.yaml"),
            now=now,
            resolved_endpoints=resolved,
        ),
    )
    result = subprocess.run(
        ["bash", str(script)],
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "XDG_STATE_HOME": str(tmp_path / "state")},
    )
    # The script names snapshots by the second: the next run must not take this one's.
    time.sleep(1)
    if result.returncode != 0:
        return result.stderr
    # macOS has no flock. The "WARNING:" of a tool is its own: btrfs has one for each
    # subvolume that a user other than root deletes.
    warnings = [
        line
        for line in result.stderr.splitlines()
        if "WARN:" in line and "flock not found" not in line
    ]
    assert warnings == []
    return None
