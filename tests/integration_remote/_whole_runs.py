"""Running a whole config, preflight included, with nbkp or the script it generates."""

import os
import subprocess
import sys
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from nbkp.backup.pipeline import run_backup
from nbkp.cliwiring.runtime import Runtime
from nbkp.config import Config
from nbkp.policy import Strictness
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.sh import ScriptOptions, generate_script
from nbkp.sync import RunOptions, SyncOutcome

type WholeRun = Callable[[Config, ResolvedEndpoints, Path, datetime], str | None]
"""Runs a config of one sync, and returns why it failed, or None when it succeeded."""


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
    )
    assert not outcome.pipeline.has_preflight_errors, outcome.pipeline.preflight
    [result] = outcome.pipeline.results
    if result.outcome is SyncOutcome.SUCCESS:
        assert result.warnings == ()
        return None
    return result.output


def run_script(
    config: Config,
    resolved: ResolvedEndpoints,
    tmp_path: Path,
    now: datetime,
) -> str | None:
    script = tmp_path / "backup.sh"
    script.write_text(
        generate_script(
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
    return None if result.returncode == 0 else result.stderr
