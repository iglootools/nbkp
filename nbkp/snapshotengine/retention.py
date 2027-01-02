"""
Which snapshots a retention keeps, decided from their timestamps alone.

The script that ``nbkp sh`` generates makes the same choice in awk: see
``nbkp_prunable_snapshots`` in ``nbkp/sh/templates/backup.sh.j2``.
"""

from collections.abc import Callable, Hashable, Iterable, Mapping
from datetime import timedelta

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

    A rule keeps the last snapshot of each of the last periods that have one, in UTC,
    as restic and Borg do. Periods without any do not count, so a drive that was away
    for a year loses nothing when it comes back.
    """
    oldest_first = sorted(snapshots, key=lambda snapshot: snapshot.timestamp)
    return frozenset(
        snapshot
        for rule, count in retention_rules.rules.items()
        for snapshot in _last_of_each_period(oldest_first, _PERIODS[rule], count)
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


def _last_of_each_period(
    oldest_first: list[Snapshot],
    period_of: Callable[[Snapshot], Hashable],
    count: PeriodCount,
) -> Iterable[Snapshot]:
    """
    Return the last snapshot of each of the last *count* periods, or of all.

    And the oldest one of all while there are fewer periods. Otherwise a rule would
    hold a single snapshot until its first period is over.
    """
    last = {period_of(s): s for s in oldest_first}
    newest_first = sorted(last.values(), key=lambda s: s.timestamp, reverse=True)
    if count == "all" or len(newest_first) < count:
        return (*newest_first, *oldest_first[:1])
    else:
        return newest_first[:count]
