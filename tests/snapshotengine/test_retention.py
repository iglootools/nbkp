"""Which snapshots each rule of ``retention-rules`` keeps."""

from datetime import UTC, datetime, timedelta

import pytest

from nbkp.config import RetentionConfig
from nbkp.fsprotocol import Snapshot
from nbkp.snapshotengine.common import plan_prune
from nbkp.snapshotengine.retention import select_kept


def _snapshots(*names: str) -> list[Snapshot]:
    return [Snapshot.from_name(f"{name}:00.000Z") for name in names]


def _kept(snapshots: list[Snapshot], retention_rules: RetentionConfig) -> list[str]:
    """Return the kept snapshots to the minute, oldest first."""
    return sorted(s.name[:16] for s in select_kept(snapshots, retention_rules))


class TestSelectKept:
    def test_last_keeps_the_newest(self) -> None:
        snapshots = _snapshots(
            "2026-01-01T10:00",
            "2026-01-01T10:01",
            "2026-01-01T10:02",
        )
        assert _kept(snapshots, RetentionConfig(last=2)) == [
            "2026-01-01T10:01",
            "2026-01-01T10:02",
        ]

    @pytest.mark.parametrize(
        ("retention_rules", "older", "newer", "next_period"),
        [
            (
                RetentionConfig(hourly=2),
                "2026-01-01T10:00",
                "2026-01-01T10:59",
                "2026-01-01T11:00",
            ),
            (
                RetentionConfig(daily=2),
                "2026-01-01T00:00",
                "2026-01-01T23:59",
                "2026-01-02T00:00",
            ),
            # A Monday, the Sunday after it, and the next Monday: one ISO week that is
            # in two years.
            (
                RetentionConfig(weekly=2),
                "2025-12-29T00:00",
                "2026-01-04T23:59",
                "2026-01-05T00:00",
            ),
            (
                RetentionConfig(monthly=2),
                "2026-02-01T00:00",
                "2026-02-28T23:59",
                "2026-03-01T00:00",
            ),
            (
                RetentionConfig(quarterly=2),
                "2026-04-01T00:00",
                "2026-06-30T23:59",
                "2026-07-01T00:00",
            ),
            (
                RetentionConfig(yearly=2),
                "2026-01-01T00:00",
                "2026-12-31T23:59",
                "2027-01-01T00:00",
            ),
        ],
    )
    def test_a_period_keeps_its_first(
        self,
        retention_rules: RetentionConfig,
        older: str,
        newer: str,
        next_period: str,
    ) -> None:
        snapshots = _snapshots(older, newer, next_period)
        assert _kept(snapshots, retention_rules) == [older, next_period]

    def test_periods_beyond_the_count_are_not_kept(self) -> None:
        snapshots = _snapshots(
            "2026-01-15T10:00",
            "2026-02-15T10:00",
            "2026-03-15T10:00",
        )
        assert _kept(snapshots, RetentionConfig(monthly=2)) == [
            "2026-02-15T10:00",
            "2026-03-15T10:00",
        ]

    def test_periods_without_a_snapshot_do_not_count(self) -> None:
        """A drive that was away for years keeps what it had."""
        snapshots = _snapshots(
            "2020-01-15T10:00",
            "2020-02-15T10:00",
            "2026-03-15T10:00",
        )
        assert len(_kept(snapshots, RetentionConfig(monthly=3))) == 3

    def test_a_snapshot_is_kept_when_any_rule_keeps_it(self) -> None:
        snapshots = _snapshots(
            "2025-12-31T10:00",
            "2026-01-10T10:00",
            "2026-01-20T10:00",
            "2026-01-21T10:00",
        )
        assert _kept(snapshots, RetentionConfig(last=2, yearly=2)) == [
            "2025-12-31T10:00",
            "2026-01-10T10:00",
            "2026-01-20T10:00",
            "2026-01-21T10:00",
        ]

    def test_both_name_forms_are_in_the_same_period(self) -> None:
        linux = Snapshot.from_name("2026-01-01T10:15:00.000Z")
        macos = Snapshot.from_name("2026-01-01T10-30-00.000Z")
        assert select_kept([linux, macos], RetentionConfig(hourly=5)) == {linux}


class TestPruningAfterEachRun:
    def test_history_thins_out_with_age(self) -> None:
        """
        Pruning every day leaves what pruning once at the end would.

        What a longer period needs must survive the shorter ones until it is over.
        """
        retention_rules = RetentionConfig(
            last=3,
            weekly=4,
            monthly=6,
            quarterly=4,
            yearly=3,
        )
        start = datetime(2024, 1, 1, 12, tzinfo=UTC)
        every_day = [
            Snapshot.create(start + timedelta(days=day)) for day in range(3 * 365)
        ]

        history: list[Snapshot] = []
        for snapshot in every_day:
            history = [*history, snapshot]
            pruned = plan_prune(history, snapshot, retention_rules)
            history = [s for s in history if s not in pruned]

        assert set(history) == select_kept(every_day, retention_rules)
        assert len(history) <= 3 + 4 + 6 + 4 + 3
        assert history[0].name.startswith("2024-01-01")
