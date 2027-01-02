"""Which snapshots each rule of ``retention-rules`` keeps."""

from datetime import UTC, datetime, timedelta

import pytest

from nbkp.config import RetentionConfig
from nbkp.config.output import format_retention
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
    def test_a_period_keeps_its_last(
        self,
        retention_rules: RetentionConfig,
        older: str,
        newer: str,
        next_period: str,
    ) -> None:
        snapshots = _snapshots(older, newer, next_period)
        assert _kept(snapshots, retention_rules) == [newer, next_period]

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
            "2026-01-20T10:00",
            "2026-01-21T10:00",
        ]

    def test_both_name_forms_are_in_the_same_period(self) -> None:
        linux = Snapshot.from_name("2026-01-01T10:15:00.000Z")
        macos = Snapshot.from_name("2026-01-01T10-30-00.000Z")
        assert select_kept([linux, macos], RetentionConfig(hourly=1)) == {macos}

    def test_all_keeps_one_of_every_period(self) -> None:
        snapshots = _snapshots(
            *(
                f"{year}-{month}-15T10:00"
                for year in range(2010, 2027)
                for month in ("01", "02")
            ),
        )
        assert _kept(snapshots, RetentionConfig(yearly="all")) == [
            # And the oldest one.
            "2010-01-15T10:00",
            *(f"{year}-02-15T10:00" for year in range(2010, 2027)),
        ]

    @pytest.mark.parametrize(
        ("retention_rules", "kept"),
        [
            (RetentionConfig(monthly=3), ["01-20", "02-25", "03-09"]),
            (RetentionConfig(monthly=5), ["01-03", "01-20", "02-25", "03-09"]),
            (RetentionConfig(yearly=1), ["03-09"]),
            (RetentionConfig(yearly=2), ["01-03", "03-09"]),
        ],
    )
    def test_the_oldest_is_kept_until_a_rule_has_its_number(
        self,
        retention_rules: RetentionConfig,
        kept: list[str],
    ) -> None:
        """What restic 0.20.0 and Borg 2.0.0b25 kept of the same backups."""
        days = ("01-03", "01-20", "02-10", "02-25", "03-05", "03-09")
        snapshots = _snapshots(*(f"2026-{day}T12:00" for day in days))
        assert _kept(snapshots, retention_rules) == [f"2026-{d}T12:00" for d in kept]

    @pytest.mark.parametrize("within", ["48h", "2d"])
    def test_within_counts_from_the_newest_snapshot(self, within: str) -> None:
        """Years ago as it is, for a drive that was away."""
        snapshots = _snapshots(
            "2020-01-01T09:59",
            "2020-01-01T10:00",
            "2020-01-01T10:01",
            "2020-01-03T10:00",
        )
        assert _kept(snapshots, RetentionConfig(within=within)) == [
            "2020-01-01T10:00",
            "2020-01-01T10:01",
            "2020-01-03T10:00",
        ]

    @pytest.mark.parametrize(
        ("within", "newest", "start"),
        [
            ("1m", "2026-03-15T10:00", "2026-02-15T10:00"),
            ("1m", "2026-03-31T10:00", "2026-02-28T10:00"),
            ("3m", "2026-01-31T10:00", "2025-10-31T10:00"),
            ("1y", "2024-02-29T10:00", "2023-02-28T10:00"),
            ("99999y", "2026-01-01T00:00", "0001-01-01T00:00"),
        ],
    )
    def test_months_and_years_are_those_of_the_calendar(
        self,
        within: str,
        newest: str,
        start: str,
    ) -> None:
        duration = RetentionConfig(within=within).within_duration
        assert duration is not None
        moments = _snapshots(newest, start)
        assert duration.before(moments[0].timestamp) == moments[1].timestamp

    def test_within_of_no_snapshot(self) -> None:
        assert select_kept([], RetentionConfig(within="1w")) == frozenset()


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
        assert history[0].name.startswith("2024-12-31")


def test_every_kind_of_rule_is_displayed() -> None:
    rules = RetentionConfig(within="2d", last=10, yearly="all")
    assert format_retention(rules) == "keep all within 2d, 10 last, all yearly"
