"""The config models of a Borg sync, and of which of its archives to keep."""

import re
from itertools import pairwise
from typing import Annotated, ClassVar, Literal, Self

from pydantic import AfterValidator, Field, model_validator

from nbkp.config.protocol.base import ConfigModel
from nbkp.config.protocol.errors import ConfigValidationErrorKind, config_error
from nbkp.config.protocol.repository import RepositorySyncConfig
from nbkp.config.protocol.retention import PeriodCount, refuse_rules_of_other_tools
from nbkp.config.protocol.routes import Route, Unserviced

# One item for each option, so that no item can be taken for a path to back up.
_OPTION = re.compile(r"--(?P<name>[a-z0-9][a-z0-9-]*)(=.*)?", re.DOTALL)

_RESERVED_OPTIONS = (
    *("repo", "dry-run", "json", "stats", "log-json", "lock-wait", "help"),
    *("tag", "group-by", "timestamp", "files-cache"),
    *("exclude", "exclude-from", "pattern", "patterns-from"),
    *("stdin-name", "stdin-user", "stdin-group", "stdin-mode"),
    *("content-from-command", "paths-from-stdin", "paths-from-command"),
    *("paths-from-shell-command", "paths-delimiter"),
)
"""What nbkp sets itself, or what would have Borg back up something else."""


def _check_option(option: str) -> str:
    match = _OPTION.fullmatch(option)
    if match is None:
        raise config_error(ConfigValidationErrorKind.INVALID_BORG_OPTION, option=option)
    # Borg takes the start of a name for the whole of it: `--dry` is `--dry-run`.
    if any(reserved.startswith(match["name"]) for reserved in _RESERVED_OPTIONS):
        raise config_error(
            ConfigValidationErrorKind.RESERVED_BORG_OPTION,
            option=f"--{match['name']}",
        )
    return option


def _periods(period: str) -> PeriodCount | None:
    return Field(
        default=None,
        description=f"Keep the last archive of this many {period}, or of `all`",
    )


class BorgRetentionConfig(ConfigModel):
    """
    Which archives Borg keeps: those that at least one rule keeps.

    Borg applies them one after the other, finest first: a period from which one rule
    kept an archive does not count for the next ones.
    """

    last: int | None = Field(
        default=None,
        ge=1,
        description="Keep this many of the newest archives",
    )
    hourly: PeriodCount | None = _periods("hours")
    daily: PeriodCount | None = _periods("days")
    weekly: PeriodCount | None = _periods("weeks, which start on Monday")
    monthly: PeriodCount | None = _periods("months")
    yearly: PeriodCount | None = _periods("years")

    @property
    def rules(self) -> dict[str, PeriodCount]:
        """Return the value of each rule that is set, by its name, finest first."""
        rules = {
            "last": self.last,
            "hourly": self.hourly,
            "daily": self.daily,
            "weekly": self.weekly,
            "monthly": self.monthly,
            "yearly": self.yearly,
        }
        return {name: value for name, value in rules.items() if value is not None}

    @model_validator(mode="before")
    @classmethod
    def _check_rules(cls, data: object) -> object:
        refuse_rules_of_other_tools(data, cls)
        return data

    @model_validator(mode="after")
    def _refuse_a_rule_without_effect(self) -> Self:
        # Borg refuses it too, but only once the backup is made.
        for (name, value), (next_name, _) in pairwise(self.rules.items()):
            if value == "all":
                raise config_error(
                    ConfigValidationErrorKind.BORG_RULE_WITHOUT_EFFECT,
                    rule=next_name,
                    all=name,
                )
        return self

    @model_validator(mode="after")
    def _require_a_rule(self) -> Self:
        # Borg refuses to prune without a rule, but only once the backup is made.
        if not self.rules:
            raise config_error(ConfigValidationErrorKind.RETENTION_WITHOUT_RULE)
        return self


class BorgSyncConfig(RepositorySyncConfig):
    """A sync that backs up a sync endpoint to an encrypted Borg 2 repository."""

    routes: ClassVar = (Route((Unserviced.SYNC_ENDPOINT,), ("borg",)),)

    type: Literal["borg"] = Field(
        default="borg",
        description="What moves the data: Borg 2, which is a beta",
    )
    program: str = Field(
        default="borg",
        pattern=r"^(/[^\r\n]*[^/\r\n]|[A-Za-z0-9_][A-Za-z0-9._+-]*)$",
        description=(
            "Name or absolute path of Borg 2 on the host of `source`, such as `borg2`"
            " where `borg` is Borg 1"
        ),
    )
    exclude: list[Annotated[str, Field(pattern=r"^[^\r\n]*\S[^\r\n]*$")]] = Field(
        default_factory=list,
        description=(
            "What to leave out, as [Borg's patterns]"
            "(https://borgbackup.readthedocs.io/en/master/usage/help.html#borg-help-patterns),"
            ' such as `["*.tmp", "pp:cache"]`. They start from what is backed up, and'
            " have no `/` in front"
        ),
    )
    retention_rules: BorgRetentionConfig | None = Field(
        default=None,
        description=(
            "Which archives to keep, of those this sync made (`null` = all of them)."
            " After each backup, Borg deletes the others and the data only they use"
        ),
    )
    options: list[Annotated[str, AfterValidator(_check_option)]] = Field(
        default_factory=list,
        description=(
            "More options for `borg create`, one an item, such as"
            ' `["--compression=zstd,10", "--exclude-caches"]`'
        ),
    )
