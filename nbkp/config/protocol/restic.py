"""The config models of a restic sync, and of which of its snapshots to keep."""

import re
from typing import Annotated, ClassVar, Literal, Self, override

from pydantic import AfterValidator, Field, model_validator

from nbkp.config.protocol.base import ConfigModel
from nbkp.config.protocol.errors import ConfigValidationErrorKind, config_error
from nbkp.config.protocol.repository import RepositorySyncConfig
from nbkp.config.protocol.retention import PeriodCount, refuse_rules_of_other_tools
from nbkp.config.protocol.routes import Route, Unserviced
from nbkp.config.protocol.slugs import SyncEndSlug, SyncSlug
from nbkp.config.protocol.subdir import Subdir

# One item for each option, so that no item can be taken for a path to back up.
_OPTION = re.compile(r"--(?P<name>[a-z0-9][a-z0-9-]*)(=.*)?", re.DOTALL)

# What nbkp sets itself, or what would undo a protection: the encryption, reading the
# source only, or finding the sync's own snapshots again.
_RESERVED_OPTION = re.compile(
    r"repo|repository-file|password-(file|command)|insecure-no-password|key-hint"
    r"|dry-run|no-lock|json|quiet|help"
    r"|host|tag|group-by|parent|time|ignore-(inode|ctime)|stdin.*"
    r"|i?exclude(-file)?|files-from(-raw|-verbatim)?"
    r"|target|delete|i?include(-file)?",
)


def _check_option(option: str) -> str:
    match = _OPTION.fullmatch(option)
    if match is None:
        raise config_error(
            ConfigValidationErrorKind.INVALID_RESTIC_OPTION,
            option=option,
        )
    if _RESERVED_OPTION.fullmatch(match["name"]):
        raise config_error(
            ConfigValidationErrorKind.RESERVED_RESTIC_OPTION,
            option=f"--{match['name']}",
        )
    return option


def _periods(period: str) -> PeriodCount | None:
    return Field(
        default=None,
        description=f"Keep the last snapshot of this many {period}, or of `all`",
    )


def _check_within(within: str) -> str:
    if within.endswith("w"):
        raise config_error(
            ConfigValidationErrorKind.RESTIC_WITHIN_IN_WEEKS,
            within=within,
            days=f"{7 * int(within[:-1])}d",
        )
    return within


class ResticRetentionConfig(ConfigModel):
    """
    Which snapshots restic keeps: those that at least one rule keeps.

    Apart from ``RetentionConfig``, as restic applies them, and has other ones.
    """

    within: Annotated[str, AfterValidator(_check_within)] | None = Field(
        default=None,
        pattern=r"^[1-9][0-9]{0,4}[hdwmy]$",
        description=(
            "Keep every snapshot of this long before the latest one, in hours, days,"
            " months or years: `36h`, `7d`, `3m`, `1y`"
        ),
    )
    last: int | None = Field(
        default=None,
        ge=1,
        description="Keep this many of the newest snapshots",
    )
    hourly: PeriodCount | None = _periods("hours")
    daily: PeriodCount | None = _periods("days")
    weekly: PeriodCount | None = _periods("weeks, which start on Monday")
    monthly: PeriodCount | None = _periods("months")
    yearly: PeriodCount | None = _periods("years")

    @property
    def rules(self) -> dict[str, str | PeriodCount]:
        """Return the value of each rule that is set, by its name."""
        rules = {
            "within": self.within,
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
    def _require_a_rule(self) -> Self:
        # restic refuses to forget without a rule, but only once the backup is made.
        if not self.rules:
            raise config_error(ConfigValidationErrorKind.RETENTION_WITHOUT_RULE)
        return self


class ResticSyncConfig(RepositorySyncConfig):
    """
    A sync that backs up a sync endpoint to an encrypted restic repository, or back.

    The way back restores the latest snapshot that another sync added to it.
    """

    routes: ClassVar = (
        Route((Unserviced.SYNC_ENDPOINT,), ("restic",)),
        Route(("restic",), (Unserviced.SYNC_ENDPOINT,)),
    )

    type: Literal["restic"] = Field(
        default="restic",
        description="What moves the data: restic",
    )
    source: SyncEndSlug = Field(
        ...,
        min_length=1,
        description="Sync endpoint to back up, or repository to restore from",
    )
    destination: SyncEndSlug = Field(
        ...,
        min_length=1,
        description="Repository, or sync endpoint when `source` is one",
    )
    source_subdir: Subdir = Field(
        default=None,
        description=(
            "Directory of `source` to copy, rather than all of it. The destination gets"
            " what is in it, without its path, and `exclude` starts from it"
        ),
    )
    snapshots_of: SyncSlug | None = Field(
        default=None,
        min_length=1,
        description=(
            "Sync whose latest snapshot is restored, by its slug when it made that."
            " Needed when `source` is a repository, which can have those of many syncs"
        ),
    )
    exclude: list[Annotated[str, Field(pattern=r"^[^\r\n]*\S[^\r\n]*$")]] = Field(
        default_factory=list,
        description=(
            "What to leave out, as [restic's patterns]"
            "(https://restic.readthedocs.io/en/stable/040_backup.html#excluding-files),"
            ' such as `["*.tmp", "/cache"]`. One that starts with `/` is for the top of'
            " what is copied, any other for anything in it, and one with `!` brings"
            " files back"
        ),
    )
    retention_rules: ResticRetentionConfig | None = Field(
        default=None,
        description=(
            "Which snapshots to keep, of those this sync made (`null` = all of them)."
            " After each backup, restic deletes the others and the data only they use"
        ),
    )
    options: list[Annotated[str, AfterValidator(_check_option)]] = Field(
        default_factory=list,
        description=(
            "More options for `restic backup` or `restic restore`, one an item, such as"
            ' `["--limit-upload=2048", "--compression=max"]`'
        ),
    )

    @property
    @override
    def edits_in_place(self) -> bool:
        """Return ``True``: a restore only writes the parts of a file that differ."""
        return True
