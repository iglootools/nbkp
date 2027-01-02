"""The config model of which snapshots to keep."""

from calendar import monthrange
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum, auto
from typing import Annotated, Literal, Self

from pydantic import Discriminator, Field, Tag, model_validator

from nbkp.config.protocol.base import ConfigModel, is_raw_mapping
from nbkp.config.protocol.errors import ConfigValidationErrorKind, config_error


class RetentionRule(StrEnum):
    """What a rule keeps one snapshot of. Each value is a field of the config."""

    LAST = auto()
    """Each snapshot: the rule keeps the newest ones."""
    HOURLY = auto()
    DAILY = auto()
    WEEKLY = auto()
    MONTHLY = auto()
    QUARTERLY = auto()
    YEARLY = auto()


_UNITS = {"h": timedelta(hours=1), "d": timedelta(days=1), "w": timedelta(weeks=1)}
_MONTHS_IN_YEAR = 12
_MONTHS = {"m": 1, "y": _MONTHS_IN_YEAR}


@dataclass(frozen=True)
class CalendarDuration:
    """A duration in months of the calendar, or in hours: a month has no fixed one."""

    months: int = 0
    time: timedelta = timedelta()

    def before(self, moment: datetime) -> datetime:
        """
        Return the time this long before *moment*.

        A month before March 31 is the last day of February. Before the year 1, it is
        the start of the calendar.
        """
        total = moment.year * _MONTHS_IN_YEAR + moment.month - 1 - self.months
        if total < _MONTHS_IN_YEAR:
            return datetime.min.replace(tzinfo=moment.tzinfo)
        year, month = divmod(total, _MONTHS_IN_YEAR)
        day = min(moment.day, monthrange(year, month + 1)[1])
        return moment.replace(year=year, month=month + 1, day=day) - self.time


PeriodCount = Annotated[
    Annotated[int, Field(ge=1), Tag("count")] | Annotated[Literal["all"], Tag("all")],
    # Without it, a wrong value is reported twice: as no number, and as not "all".
    Discriminator(lambda value: "all" if isinstance(value, str) else "count"),
]
"""How many periods a rule keeps a snapshot of."""


def _periods(description: str) -> PeriodCount | None:
    return Field(default=None, description=description)


def refuse_rules_of_other_tools(rules: object, model: type[ConfigModel]) -> None:
    """Raise an error for one of *rules* that *model* lacks and another tool has."""
    if is_raw_mapping(rules):
        for name in rules:
            if name in RetentionConfig.model_fields and name not in model.model_fields:
                raise config_error(
                    ConfigValidationErrorKind.RETENTION_RULE_OF_ANOTHER_TOOL,
                    rule=name,
                    rules=list(model.model_fields),
                )


class RetentionConfig(ConfigModel):
    """
    Which snapshots to keep: those that at least one rule keeps.

    A rule keeps the last snapshot of each period, and the oldest one of all until it
    has as many as it says. The latest one is kept whatever the rules say.
    """

    within: str | None = Field(
        default=None,
        pattern=r"^[1-9][0-9]{0,4}[hdwmy]$",
        description=(
            "Keep every snapshot of this long before the latest one, in hours, days,"
            " weeks, months or years: `36h`, `2d`, `1w`, `3m`, `1y`"
        ),
    )
    last: int | None = Field(
        default=None,
        ge=1,
        description="Keep this many of the newest snapshots",
    )
    hourly: PeriodCount | None = _periods("Keep the last snapshot of this many hours")
    daily: PeriodCount | None = _periods("Keep the last snapshot of this many days")
    weekly: PeriodCount | None = _periods(
        "Keep the last snapshot of this many weeks, which start on Monday",
    )
    monthly: PeriodCount | None = _periods(
        "Keep the last snapshot of this many months",
    )
    quarterly: PeriodCount | None = _periods(
        "Keep the last snapshot of this many quarters, which start in January, April,"
        " July and October",
    )
    yearly: PeriodCount | None = _periods("Keep the last snapshot of this many years")

    @property
    def within_duration(self) -> CalendarDuration | None:
        """Return ``within`` as a duration."""
        if self.within is None:
            return None
        number, unit = int(self.within[:-1]), self.within[-1]
        if unit in _MONTHS:
            return CalendarDuration(months=number * _MONTHS[unit])
        else:
            return CalendarDuration(time=number * _UNITS[unit])

    @property
    def rules(self) -> dict[RetentionRule, PeriodCount]:
        """Return how many snapshots each rule that counts keeps, if it is set."""
        counts = {
            RetentionRule.LAST: self.last,
            RetentionRule.HOURLY: self.hourly,
            RetentionRule.DAILY: self.daily,
            RetentionRule.WEEKLY: self.weekly,
            RetentionRule.MONTHLY: self.monthly,
            RetentionRule.QUARTERLY: self.quarterly,
            RetentionRule.YEARLY: self.yearly,
        }
        return {rule: count for rule, count in counts.items() if count is not None}

    @model_validator(mode="after")
    def _require_a_rule(self) -> Self:
        # Pruning would otherwise delete all but the latest snapshot, which nobody asks
        # for with an empty section.
        if self.within is None and not self.rules:
            raise config_error(ConfigValidationErrorKind.RETENTION_WITHOUT_RULE)
        return self
