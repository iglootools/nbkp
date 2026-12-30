"""Tests for what decides which tests run where (docs/test-runtimes.md)."""

from pathlib import Path
from typing import Any

import yaml
from iglootools.project import load_settings

from tests._runtimes import DEFAULT_RUNTIME, Capability, RuntimeKind
from tests._runtimes.capabilities import (
    runs_nowhere,
    why_skipped,
)

_ROOT = Path(__file__).parents[1]
_WORKFLOWS = _ROOT / ".github" / "workflows"

_WEEKLY = {RuntimeKind.WSL2: "test-wsl2"}
"""The runtimes no pull request runs on, and the workflow and job that run each."""


def test_iglootools_knows_the_same_runtimes_and_default() -> None:
    declared = load_settings(_ROOT).runtimes

    assert declared is not None
    assert {runtime.name for runtime in declared.all} == set(RuntimeKind)
    assert declared.default.name == DEFAULT_RUNTIME


def test_a_test_of_a_local_volume_runs_beside_the_volumes_only() -> None:
    needs = frozenset({Capability.LOCAL_BTRFS})

    here = why_skipped(needs, DEFAULT_RUNTIME, beside_volumes=False)
    assert here == "runs on the storage host, through test_local_volumes.py"
    assert why_skipped(needs, DEFAULT_RUNTIME, beside_volumes=True) is None


def test_a_test_is_skipped_with_what_the_runtime_lacks() -> None:
    needs = frozenset({Capability.LOCAL_ZFS})

    docker = why_skipped(needs, RuntimeKind.DOCKER_SYSTEMD, beside_volumes=True)
    assert docker == "docker-systemd does not provide: ZFS where nbkp runs"
    assert why_skipped(needs, RuntimeKind.MACHINE, beside_volumes=True) is None


def test_needs_that_no_runtime_provides_together_run_nowhere() -> None:
    host, btrfs = Capability.STORAGE_HOST, Capability.LOCAL_BTRFS
    provides = {
        RuntimeKind.DOCKER_SYSTEMD: frozenset({host}),
        RuntimeKind.DOCKER_NOSYSTEMD: frozenset({btrfs}),
    }

    assert runs_nowhere(frozenset({host, btrfs}), provides)
    assert not runs_nowhere(frozenset({btrfs}), provides)
    assert not runs_nowhere(frozenset(), provides)


def test_every_runtime_runs_in_ci() -> None:
    jobs = _read_jobs("preflight")
    on_pull_requests = set(jobs["test"]["strategy"]["matrix"]["runtime"])

    assert on_pull_requests == set(RuntimeKind) - set(_WEEKLY)
    for runtime, name in _WEEKLY.items():
        assert _read_jobs(name)[name]["steps"][-1]["run"].endswith(
            f"iglootools repo test --test-runtime {runtime}",
        )


def test_ci_runs_every_shard() -> None:
    matrix = _read_jobs("preflight")["test"]["strategy"]["matrix"]
    (left_out,) = matrix["exclude"]
    shards = [job.pop("shard") for job in matrix["include"]]

    assert shards == [f"{n}/{len(shards)}" for n in range(1, len(shards) + 1)]
    assert all(job == left_out for job in matrix["include"])


def _read_jobs(workflow: str) -> dict[str, Any]:
    text = (_WORKFLOWS / f"{workflow}.yml").read_text(encoding="utf-8")
    return yaml.safe_load(text)["jobs"]
