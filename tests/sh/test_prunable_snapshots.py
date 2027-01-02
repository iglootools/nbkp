"""The generated script deletes the same snapshots as ``nbkp run``."""

import random
import re
import subprocess
from datetime import UTC, datetime, timedelta
from itertools import accumulate

import pytest

from nbkp.config import RetentionConfig, RetentionRule
from nbkp.fsprotocol import Snapshot
from nbkp.remote.resolution import resolve_all_endpoints
from nbkp.sh import ScriptOptions
from nbkp.sh.steps import format_rules
from nbkp.snapshotengine.common import plan_prune
from tests._scripts import script_of
from tests.nas import nas_config

_EPOCH = datetime(1999, 12, 20, tzinfo=UTC)
"""Before a leap day in a year divisible by 400."""


def _selection() -> str:
    """Return the shell function that selects, from a whole generated script."""
    config = nas_config(snapshots="btrfs", retention_rules=RetentionConfig(last=1))
    script = script_of(
        config,
        ScriptOptions(platform="linux", config_path="c.yaml"),
        now=datetime(2026, 1, 1, tzinfo=UTC),
        resolved_endpoints=resolve_all_endpoints(config),
    )
    match = re.search(
        r"^nbkp_prunable_snapshots\(\) \{\n.*?^\}\n",
        script,
        re.MULTILINE | re.DOTALL,
    )
    assert match is not None
    return match[0]


def _prunable(
    names: list[str],
    latest: str,
    retention_rules: RetentionConfig,
) -> list[str]:
    rules = format_rules(retention_rules)
    call = 'nbkp_prunable_snapshots "$1" "$2"'
    result = subprocess.run(
        ["bash", "-c", f"{_selection()}\n{call}", "-", latest, rules],
        input="".join(f"{name}\n" for name in names),
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.split()


def _random_case(
    rng: random.Random,
) -> tuple[list[Snapshot], Snapshot, RetentionConfig]:
    """Return snapshots of both name forms, minutes to months apart."""
    gaps = [
        timedelta(minutes=rng.choice((7, 50, 600, 2000, 11000, 60000)) * rng.random())
        for _ in range(rng.randint(1, 120))
    ]
    start = _EPOCH + timedelta(days=rng.randint(0, 9000))
    snapshots = [
        Snapshot.create(start + offset, macos_local=rng.random() < 0.5)
        for offset in accumulate(gaps)
    ]
    rules = rng.sample(list(RetentionRule), rng.randint(1, len(RetentionRule)))
    counts: dict[str, int | str] = {rule.value: rng.randint(1, 8) for rule in rules}
    if rules[0] is not RetentionRule.LAST and rng.random() < 0.3:
        counts[rules[0].value] = "all"
    within = (
        f"{rng.randint(1, 60)}{rng.choice('hdwmy')}" if rng.random() < 0.5 else None
    )
    retention_rules = RetentionConfig.model_validate({"within": within, **counts})
    # Most often the newest, else one that failed syncs left snapshots after.
    latest = snapshots[-1] if rng.random() < 0.7 else rng.choice(snapshots)
    return snapshots, latest, retention_rules


@pytest.mark.parametrize("seed", range(60))
def test_script_prunes_what_run_does(seed: int) -> None:
    snapshots, latest, retention_rules = _random_case(random.Random(seed))  # noqa: S311 -- test data
    expected = [s.name for s in plan_prune(snapshots, latest, retention_rules)]
    assert (
        _prunable([s.name for s in snapshots], latest.name, retention_rules) == expected
    )


@pytest.mark.parametrize("rule", list(RetentionRule))
def test_script_and_run_agree_on_every_day_of_a_century(rule: RetentionRule) -> None:
    """Each period starts on the same day in awk as in Python."""
    snapshots = [Snapshot.create(_EPOCH + timedelta(days=d)) for d in range(36600)]
    retention_rules = RetentionConfig.model_validate({rule.value: 10000})
    expected = [s.name for s in plan_prune(snapshots, snapshots[-1], retention_rules)]
    assert (
        _prunable([s.name for s in snapshots], snapshots[-1].name, retention_rules)
        == expected
    )


def test_script_prunes_nothing_without_a_snapshot() -> None:
    assert _prunable([], "", RetentionConfig(last=1)) == []


def test_script_counts_every_snapshot_without_a_latest() -> None:
    names = ["2026-01-01T00:00:00.000Z", "2026-01-02T00:00:00.000Z"]
    assert _prunable(names, "", RetentionConfig(last=1)) == names[:1]


@pytest.mark.parametrize("within", ["1h", "1d", "1w", "1m", "13m", "1y"])
def test_script_includes_the_very_start_of_within(within: str) -> None:
    # There is no February 31, and in 2024 there is a 29.
    newest = datetime(2024, 3, 31, 0, 0, 30, 5000, tzinfo=UTC)
    retention_rules = RetentionConfig(within=within)
    duration = retention_rules.within_duration
    assert duration is not None
    start = duration.before(newest)
    times = [start - timedelta(milliseconds=1), start, newest]
    names = [Snapshot.create(time).name for time in times]
    assert _prunable(names, names[-1], retention_rules) == names[:1]


@pytest.mark.parametrize("within", ["99999m", "99999y", "99999w"])
def test_script_keeps_all_within_more_than_the_calendar(within: str) -> None:
    names = ["1999-01-01T00:00:00.000Z", "2026-01-01T00:00:00.000Z"]
    assert not _prunable(names, names[-1], RetentionConfig(within=within))
