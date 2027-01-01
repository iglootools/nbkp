"""The config model of which snapshots to keep."""

from datetime import timedelta
from enum import StrEnum, auto
from typing import Annotated, Any, Literal, Self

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

PeriodCount = Annotated[
    Annotated[int, Field(ge=1), Tag("count")] | Annotated[Literal["all"], Tag("all")],
    # Without it, a wrong value is reported twice: as no number, and as not "all".
    Discriminator(lambda value: "all" if isinstance(value, str) else "count"),
]
"""How many periods a rule keeps a snapshot of."""


def _periods(description: str) -> PeriodCount | None:
    return Field(default=None, description=description)


class RetentionConfig(ConfigModel):
    """
    Which snapshots to keep: those that at least one rule keeps.

    The latest one is kept whatever the rules say.
    """

    within: str | None = Field(
        default=None,
        pattern=r"^[1-9][0-9]{0,4}[hdw]$",
        description=(
            "Keep every snapshot of this long before the latest one, in hours, days or"
            " weeks: `36h`, `2d`, `1w`"
        ),
    )
    last: int | None = Field(
        default=None,
        ge=1,
        description="Keep this many of the newest snapshots",
    )
    hourly: PeriodCount | None = _periods("Keep the first snapshot of this many hours")
    daily: PeriodCount | None = _periods("Keep the first snapshot of this many days")
    weekly: PeriodCount | None = _periods(
        "Keep the first snapshot of this many weeks, which start on Monday",
    )
    monthly: PeriodCount | None = _periods(
        "Keep the first snapshot of this many months",
    )
    quarterly: PeriodCount | None = _periods(
        "Keep the first snapshot of this many quarters, which start in January, April,"
        " July and October",
    )
    yearly: PeriodCount | None = _periods("Keep the first snapshot of this many years")

    @property
    def within_duration(self) -> timedelta | None:
        """Return ``within`` as a duration."""
        if self.within is None:
            return None
        else:
            return int(self.within[:-1]) * _UNITS[self.within[-1]]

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


def refuse_max_snapshots(data: Any) -> Any:  # noqa: ANN401 -- unvalidated input
    """
    Refuse the key that ``retention-rules`` replaced, with the limit it had.

    Without this, a config from before would only be told that the key is unknown.
    """
    if is_raw_mapping(data) and "max-snapshots" in data:
        raise config_error(
            ConfigValidationErrorKind.MAX_SNAPSHOTS_REPLACED,
            limit=data["max-snapshots"],
        )
    return data
