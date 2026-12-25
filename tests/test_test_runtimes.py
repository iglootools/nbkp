"""Tests for the choice of the test runtime (docs/test-runtimes.md)."""

from pathlib import Path

import yaml
from iglootools.project import load_settings

from tests._runtimes import DEFAULT_RUNTIME, RuntimeKind

_ROOT = Path(__file__).parents[1]
_WORKFLOW = _ROOT / ".github" / "workflows" / "preflight.yml"


def test_iglootools_knows_the_same_runtimes_and_default() -> None:
    declared = load_settings(_ROOT).runtimes

    assert declared is not None
    assert {runtime.name for runtime in declared.all} == set(RuntimeKind)
    assert declared.default.name == DEFAULT_RUNTIME


def test_every_runtime_runs_in_ci() -> None:
    jobs = yaml.safe_load(_WORKFLOW.read_text())["jobs"]

    assert set(jobs["test"]["strategy"]["matrix"]["runtime"]) == set(RuntimeKind)
