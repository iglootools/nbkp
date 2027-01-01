"""The config model of which snapshots to keep."""

from enum import StrEnum, auto
from typing import Any, Self

from pydantic import Field, model_validator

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


def _rule(description: str) -> int | None:
    return Field(default=None, ge=1, description=description)


class RetentionConfig(ConfigModel):
    """
    Which snapshots to keep: those that at least one rule keeps.

    The latest one is kept whatever the rules say.
    """

    last: int | None = _rule("Keep this many of the newest snapshots")
    hourly: int | None = _rule("Keep the first snapshot of this many hours")
    daily: int | None = _rule("Keep the first snapshot of this many days")
    weekly: int | None = _rule(
        "Keep the first snapshot of this many weeks, which start on Monday",
    )
    monthly: int | None = _rule("Keep the first snapshot of this many months")
    quarterly: int | None = _rule(
        "Keep the first snapshot of this many quarters, which start in January, April,"
        " July and October",
    )
    yearly: int | None = _rule("Keep the first snapshot of this many years")

    @property
    def rules(self) -> dict[RetentionRule, int]:
        """Return how many snapshots each rule keeps, without the rules not set."""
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
        if not self.rules:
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
