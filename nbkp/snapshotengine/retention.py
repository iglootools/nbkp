"""
Which snapshots a retention keeps, decided from their timestamps alone.

The script that ``nbkp sh`` generates makes the same choice in awk: see
``nbkp_prunable_snapshots`` in ``nbkp/sh/templates/backup.sh.j2``.
"""

from collections.abc import Callable, Hashable, Iterable, Mapping
from datetime import timedelta
from itertools import islice

from nbkp.config import PeriodCount, RetentionConfig, RetentionRule
from nbkp.fsprotocol import Snapshot

_PERIODS: Mapping[RetentionRule, Callable[[Snapshot], Hashable]] = {
    # Every snapshot is a period of its own.
    RetentionRule.LAST: lambda s: s.name,
    RetentionRule.HOURLY: lambda s: f"{s.timestamp:%Y-%m-%dT%H}",
    RetentionRule.DAILY: lambda s: s.timestamp.date(),
    # The ISO week: from Monday, and in the year that has most of its days.
    RetentionRule.WEEKLY: lambda s: s.timestamp.isocalendar()[:2],
    RetentionRule.MONTHLY: lambda s: (s.timestamp.year, s.timestamp.month),
    RetentionRule.QUARTERLY: lambda s: (s.timestamp.year, (s.timestamp.month + 2) // 3),
    RetentionRule.YEARLY: lambda s: s.timestamp.year,
}


def select_kept(
    snapshots: Iterable[Snapshot],
    retention_rules: RetentionConfig,
) -> frozenset[Snapshot]:
    """
    Return those of *snapshots* that a rule of *retention_rules* keeps.

    A rule keeps the first snapshot of each of the last periods that have one, in UTC.
    Periods without any do not count, so a drive that was away for a year loses nothing
    when it comes back.
    """
    oldest_first = sorted(snapshots, key=lambda snapshot: snapshot.timestamp)
    return frozenset(
        snapshot
        for rule, count in retention_rules.rules.items()
        for snapshot in _first_of_each_period(oldest_first, _PERIODS[rule], count)
    ) | frozenset(_within(oldest_first, retention_rules.within_duration))


def _within(
    oldest_first: list[Snapshot],
    duration: timedelta | None,
) -> Iterable[Snapshot]:
    """
    Return the snapshots at most *duration* older than the newest one.

    Counted from now, all would be too old on a drive that was away for longer.
    """
    if duration is None or not oldest_first:
        return ()
    else:
        since = oldest_first[-1].timestamp - duration
        return (s for s in oldest_first if s.timestamp >= since)


def _first_of_each_period(
    oldest_first: list[Snapshot],
    period_of: Callable[[Snapshot], Hashable],
    count: PeriodCount,
) -> Iterable[Snapshot]:
    """Return the first snapshot of each of the last *count* periods, or of all."""
    first = {period_of(s): s for s in reversed(oldest_first)}
    return islice(
        sorted(first.values(), key=lambda s: s.timestamp, reverse=True),
        None if count == "all" else count,
    )
