"""Tests for what decides which tests run where (docs/test-runtimes.md)."""

from pathlib import Path
from typing import Any

import pytest
import yaml
from iglootools.api import load_settings

from tests._runtimes import DEFAULT_RUNTIME, Capability, RuntimeKind
from tests._runtimes.capabilities import (
    runs_nowhere,
    why_skipped,
)
from tests._runtimes.scope import covers

_ROOT = Path(__file__).parents[1]
_WORKFLOWS = _ROOT / ".github" / "workflows"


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


def test_what_docker_can_run_is_covered_there() -> None:
    docker, machine = RuntimeKind.DOCKER_SYSTEMD, RuntimeKind.MACHINE
    host = frozenset({Capability.STORAGE_HOST})

    assert covers(docker, machine, host)
    assert not covers(docker, machine, host | {Capability.REMOTE_ZFS})


def test_the_local_volumes_are_only_covered_where_there_are_as_many_kinds() -> None:
    docker, machine = RuntimeKind.DOCKER_SYSTEMD, RuntimeKind.MACHINE
    host = frozenset({Capability.STORAGE_HOST})

    assert not covers(docker, machine, host, runs_others=True)
    assert covers(docker, RuntimeKind.DOCKER_NOSYSTEMD, host, runs_others=True)


def test_every_test_runs_in_ci_each_week() -> None:
    job = _read_jobs("test-weekly")["test"]
    wsl2 = _read_workflow("test-wsl2")

    assert set(job["strategy"]["matrix"]["runtime"]) == set(RuntimeKind) - {
        RuntimeKind.WSL2,
    }
    assert "--weekly" in job["env"]["PYTEST_ADDOPTS"]
    assert "--not-on" not in job["env"]["PYTEST_ADDOPTS"]
    assert wsl2["jobs"]["test-wsl2"]["steps"][-1]["run"].endswith(
        "iglootools repo checks test --test-runtime wsl2",
    )
    assert wsl2["env"]["PYTEST_ADDOPTS"] == "--weekly"
    assert "PYTEST_ADDOPTS" in wsl2["env"]["WSLENV"].split(":")


def test_a_pull_request_runs_each_suite_on_the_default_runtime() -> None:
    jobs = _read_jobs("preflight")["test"]["strategy"]["matrix"]["include"]
    on_runtime = {
        suite.name for suite in load_settings(_ROOT).suites or () if suite.on_runtime
    }

    assert {
        job["suite"] for job in jobs if job["runtime"] == DEFAULT_RUNTIME
    } == on_runtime


@pytest.mark.parametrize("workflow", ["preflight", "test-weekly"])
def test_ci_runs_every_shard(workflow: str) -> None:
    matrix = _read_jobs(workflow)["test"]["strategy"]["matrix"]
    split = [job for job in matrix["include"] if "shard" in job]

    assert [job["shard"] for job in split] == [
        f"{n}/{len(split)}" for n in range(1, len(split) + 1)
    ]
    # One suite on one runtime, which nothing else runs whole.
    (whole,) = {(job["suite"], job["runtime"]) for job in split}
    assert matrix.get("exclude", []) in (
        [],
        [dict(zip(("suite", "runtime"), whole, strict=True))],
    )


def _read_workflow(workflow: str) -> dict[str, Any]:
    text = (_WORKFLOWS / f"{workflow}.yml").read_text(encoding="utf-8")
    return yaml.safe_load(text)


def _read_jobs(workflow: str) -> dict[str, Any]:
    return _read_workflow(workflow)["jobs"]
