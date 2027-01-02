"""The config models of a sync and its rsync options and filter rules."""

import re
from itertools import zip_longest
from pathlib import Path
from typing import Annotated, Any, ClassVar, Literal, get_args, override

from pydantic import AfterValidator, Field, field_validator, model_validator
from pydantic_core import PydanticCustomError

from nbkp.config.protocol.base import ConfigModel, is_raw_mapping, is_raw_sequence
from nbkp.config.protocol.borg import BorgSyncConfig
from nbkp.config.protocol.credentials import CredentialId, EnvVarName, SecretVariables
from nbkp.config.protocol.database import DatabaseSyncConfig
from nbkp.config.protocol.ends import Commands
from nbkp.config.protocol.errors import ConfigValidationErrorKind, config_error
from nbkp.config.protocol.forge import ForgeSyncConfig
from nbkp.config.protocol.git import GitSyncConfig
from nbkp.config.protocol.in_place_snapshots import InPlaceSnapshotSyncConfig
from nbkp.config.protocol.rclone import RcloneSyncConfig
from nbkp.config.protocol.restic import ResticSyncConfig
from nbkp.config.protocol.routes import (
    BETWEEN_SYNC_ENDPOINTS,
    EndKind,
    Route,
    Unserviced,
)
from nbkp.config.protocol.slugs import SyncEndpointSlug
from nbkp.config.protocol.sync_base import BaseSyncConfig, HostSyncConfig
from nbkp.config.protocol.system_files import SystemFilters, every_preset

VanishedFiles = Literal["fail", "warn"]
"""What a sync does when files vanish from its source while rsync transfers it."""


# The rule that empties the list of filters, short and long.
_CLEARING_RULE = re.compile(r"\s*(?:!|clear\b)")

# An option that adds a filter, with its value unless that is the next argument.
_FILTER_OPTION = re.compile(r"(?:--filter|-f)(?:=?(?P<rule>.+))?")
_PATTERN_OPTION = re.compile(r"--(?:exclude|include)(?:=(?P<pattern>.*))?")


def _refuse_clearing(rule: str) -> str:
    """
    Return *rule*, unless it clears the filters before it.

    Those are nbkp's own: without them, ``--delete`` removes the sentinels of the
    destination.
    """
    if _CLEARING_RULE.match(rule):
        raise config_error(ConfigValidationErrorKind.CLEARING_FILTER, got=rule)
    return rule


def _refuse_clearing_options(options: list[str]) -> list[str]:
    """Return *options*, unless one adds a filter that clears those before it."""
    for option, following in zip_longest(options, options[1:], fillvalue=""):
        if match := _FILTER_OPTION.fullmatch(option):
            _refuse_clearing(match["rule"] or following)
        # There, only a lone "!" is a rule. Anything else is a pattern.
        elif match := _PATTERN_OPTION.fullmatch(option):
            pattern = following if match["pattern"] is None else match["pattern"]
            if pattern == "!":
                _refuse_clearing(pattern)
    return options


class RsyncOptions(ConfigModel):
    """
    How a sync runs rsync.

    The flags it adds to, or uses instead of, nbkp's defaults, and how it treats files
    that vanish during the transfer.
    """

    compress: bool = Field(default=False, description="Enable rsync `--compress`")
    checksum: bool = Field(default=False, description="Enable rsync `--checksum`")
    default_options_override: list[str] | None = Field(
        default=None,
        description=(
            "Replace the default rsync flags; the sentinel filters"
            " (`--filter=H .nbkp-*`, `--filter=P .nbkp-*`), and those of"
            " `system-filters`, are always kept"
        ),
    )
    extra_options: Annotated[
        list[str],
        AfterValidator(_refuse_clearing_options),
    ] = Field(
        default_factory=list,
        description="Additional flags appended after defaults",
    )
    vanished_files: VanishedFiles = Field(
        default="fail",
        description=(
            "What the sync does when files vanish from the source between rsync's"
            " scan and their transfer (rsync exit code 24)."
            " `fail`: the sync fails, and a new hard-link snapshot is discarded."
            " `warn`: the sync succeeds with a `vanished-files` warning, its snapshot"
            " is kept and `latest` moves to it."
            " Choose `warn` for a source in use while it is backed up, such as a"
            " home directory, where files often disappear mid-run"
        ),
    )


_DIR_MERGE_OPTS = {"path", "exclude-self"}


def _validate_dir_merge_opts(opts: dict[str, Any]) -> None:
    unknown = set(opts) - _DIR_MERGE_OPTS
    if unknown:
        raise config_error(
            ConfigValidationErrorKind.UNKNOWN_DIR_MERGE_OPTION,
            unknown=sorted(unknown),
            allowed=sorted(_DIR_MERGE_OPTS),
        )


def _dir_merge_rules(item: object, opts: dict[str, Any]) -> list[str]:
    """
    Translate structured ``dir-merge`` options into their rsync filter rules.

    ``path`` must be a non-empty string and ``exclude-self`` a boolean:
    anything else would render as a bogus rule (``dir-merge None``) or a
    truthy string (``"false"``), silently missing the intended filter.
    """
    exclude_self = opts.get("exclude-self", False)
    match opts:
        case {"path": str() as path} if path and isinstance(exclude_self, bool):
            return [f"dir-merge {path}", *([f"- {path}"] if exclude_self else [])]
        case _:
            raise _invalid_filter(item)


def _filter_rules(item: object) -> list[str]:
    """
    Translate one ``filters`` entry into its rsync filter rule(s).

    Most entries map to a single rule; ``dir-merge`` with ``exclude-self``
    maps to two (the merge plus an exclude of the filter file itself).
    """
    match item:
        case str():
            return [_refuse_clearing(item)]
        case _ if is_raw_mapping(item) and len(item) != 1:
            # Mapping patterns ignore extra keys, so without this guard
            # ``{include: a, exclude: b}`` would keep the include and drop
            # the exclude.
            raise _invalid_filter(item)
        case {"include": str() as pattern}:
            return [f"+ {pattern}"]
        case {"exclude": str() as pattern}:
            return [f"- {pattern}"]
        case {"merge": str() as path}:
            return [f"merge {Path(path).expanduser()}"]
        case {"dir-merge": str() as path}:
            return [f"dir-merge {path}"]
        case {"dir-merge": object() as opts} if is_raw_mapping(opts):
            _validate_dir_merge_opts(opts)
            return _dir_merge_rules(item, opts)
        case _:
            raise _invalid_filter(item)


def _invalid_filter(item: object) -> PydanticCustomError:
    return config_error(
        ConfigValidationErrorKind.INVALID_FILTER,
        got=repr(item),
    )


class RsyncSyncConfig(BaseSyncConfig):
    """
    A sync that runs rsync from a source to a destination sync endpoint.

    ``filters`` holds rsync filter rules once validated: the config's
    ``include``/``exclude``/``merge``/``dir-merge`` entries are translated into
    rule strings.
    """

    routes: ClassVar = (BETWEEN_SYNC_ENDPOINTS,)

    type: Literal["rsync"] = Field(
        default="rsync",
        description=(
            "What moves the data: `rsync`, the default, `git`, `forge`, `rclone`,"
            " `restic`, `borg`, `database` or `command`"
        ),
    )
    source: SyncEndpointSlug = Field(
        ...,
        min_length=1,
        description="Source sync endpoint slug",
    )
    destination: SyncEndpointSlug = Field(
        ...,
        min_length=1,
        description="Destination sync endpoint slug",
    )
    rsync_options: RsyncOptions = Field(
        default_factory=RsyncOptions,
        description="Rsync flag configuration",
    )
    system_filters: SystemFilters = Field(default_factory=every_preset)
    filters: list[str] = Field(
        default_factory=list,
        description="Rsync filter rules (see below)",
    )
    filter_file: str | None = Field(
        default=None,
        description="Path to external rsync filter file",
    )

    @field_validator("filter_file", mode="before")
    @classmethod
    def normalize_filter_file(cls, v: object) -> object:
        """Return the filter file path with ``~`` expanded."""
        # Non-strings pass through so pydantic rejects them rather than
        # silently dropping the filter file.
        match v:
            case str():
                return str(Path(v).expanduser())
            case _:
                return v

    @field_validator("filters", mode="before")
    @classmethod
    def normalize_filters(cls, v: object) -> object:
        """
        Translate the raw ``filters`` entries into rsync filter rule strings.

        Raises a ``filters-not-a-list`` error for a mapping or a single string,
        whose entries would otherwise be misread, and an ``invalid-filter`` or
        ``unknown-dir-merge-option`` error for an entry it cannot translate.
        """
        match v:
            case _ if is_raw_sequence(v):
                return [rule for item in v for rule in _filter_rules(item)]
            case dict():
                raise config_error(
                    ConfigValidationErrorKind.FILTERS_NOT_A_LIST,
                    shape="mapping",
                    got=f"{v!r}",
                )
            case str():
                # Iterating a string would yield one filter rule per character.
                raise config_error(
                    ConfigValidationErrorKind.FILTERS_NOT_A_LIST,
                    shape="string",
                    got=repr(v),
                )
            case _:
                # Let pydantic report the type mismatch (e.g. null, a number).
                return v

    def merge_file_rules(self) -> list[str]:
        """
        Return the rules that make rsync read a filter file: merge and filter-file.

        rsync opens these files itself, on the host where it runs, so a remote-to-remote
        sync, whose rsync runs on the server, cannot use them (see
        ``Config._remote_merge_filter_errors``). ``dir-merge`` rules are left out:
        rsync reads their files from the tree it transfers, wherever it runs.
        """
        return [
            *(rule for rule in self.filters if _MERGE_RULE.match(rule)),
            *([f"merge {self.filter_file}"] if self.filter_file is not None else []),
        ]


# A merge rule, long (``merge``, ``merge,-``) or short (``.``, ``.-``), followed by
# the space or underscore rsync accepts before the file name. No other rule starts
# with ``merge`` or ``.``, and ``dir-merge`` starts with ``d``.
_MERGE_RULE = re.compile(r"\s*(?:merge(?:,[^\s_]*)?|\.[^\s_]*)[\s_]")


SOURCE_PLACEHOLDER = "{source}"
DESTINATION_PLACEHOLDER = "{destination}"


_FilePath = Annotated[str, Field(pattern=r"^~?/.*[^/]$")]


class CommandSyncConfig(HostSyncConfig):
    """
    A sync that runs a command of the user's, for a tool nbkp has no engine for.

    nbkp cannot tell what the command does. It runs it on the host that holds the
    endpoints, and handles what surrounds it: availability, order, snapshots, reports.
    """

    routes: ClassVar = (
        Route(
            (Unserviced.SYNC_ENDPOINT, Unserviced.NOTHING),
            (Unserviced.SYNC_ENDPOINT, Unserviced.NOTHING),
        ),
    )

    type: Literal["command"] = Field(
        default="command",
        description="What moves the data: a command of yours",
    )
    source: SyncEndpointSlug | None = Field(
        default=None,
        min_length=1,
        description=(
            "Sync endpoint the command reads."
            " Optional, but the sync needs a source or a destination"
        ),
    )
    destination: SyncEndpointSlug | None = Field(
        default=None,
        min_length=1,
        description="Sync endpoint the command writes. Optional, as `source` is",
    )
    command: list[Annotated[str, Field(min_length=1)]] = Field(
        ...,
        min_length=1,
        description=(
            "Program and arguments, run without a shell on the host that holds the"
            " endpoints. `{source}` and `{destination}` are replaced by the directories"
            " to read and write"
        ),
    )
    requires: list[Annotated[str, Field(min_length=1)]] = Field(
        default_factory=list,
        description=(
            "Other programs the command needs. Preflight checks that they, and the"
            " programs of `command` and `available-when`, are installed on the host"
        ),
    )
    available_when: list[Annotated[str, Field(min_length=1)]] = Field(
        default_factory=list,
        description=(
            "Program and arguments that succeed when what `command` talks to can be"
            ' reached, such as `[nc, -z, dav.example.com, "443"]`. When it fails, or'
            " takes over 30 seconds, the sync is inactive, as when a drive is absent"
        ),
    )
    credentials: SecretVariables = Field(
        default_factory=dict,
        description=(
            "Secrets `command` gets as environment variables: the name of each"
            " variable, and the id its secret has in the `credential-provider`, such as"
            " `{DAV_PASSWORD: dav-password}`"
        ),
    )
    config_files: dict[EnvVarName, _FilePath] = Field(
        default_factory=dict,
        description=(
            "Files of the machine that runs nbkp that `command` needs: the name of the"
            " environment variable that gets the path, and the file, such as"
            " `{VDIRSYNCER_CONFIG: ~/.config/vdirsyncer/config}`. A remote host gets a"
            " copy of each, deleted afterwards, which takes `allow-remote`. nbkp cannot"
            " tell whether a file [holds secrets](#which-files-a-command-can-be-sent)"
        ),
    )
    dry_run_args: list[str] = Field(
        default_factory=list,
        description=(
            "Arguments appended to `command` by `run --dry-run`, so that the tool"
            " previews its own work, such as `[--dry-run]`. Without them a dry run"
            " shows the command and does not run it"
        ),
    )

    @property
    @override
    def credential_ids(self) -> tuple[CredentialId, ...]:
        return tuple(dict.fromkeys(self.credentials.values()))

    @property
    @override
    def unnamed_sources(self) -> tuple[Commands, ...]:
        return (Commands(),)

    @property
    @override
    def edits_in_place(self) -> bool:
        """Return ``True``, as nobody knows what the command does."""
        return True

    @model_validator(mode="after")
    def validate_endpoints(self) -> CommandSyncConfig:
        """Check the endpoints that are needed, and that no variable is given twice."""
        if not self.ends:
            raise config_error(
                ConfigValidationErrorKind.SYNC_WITHOUT_ENDPOINT,
                sync=self.slug,
            )
        for placeholder, slug in (
            (SOURCE_PLACEHOLDER, self.source),
            (DESTINATION_PLACEHOLDER, self.destination),
        ):
            args = [*self.command, *self.available_when, *self.dry_run_args]
            if slug is None and any(placeholder in arg for arg in args):
                raise config_error(
                    ConfigValidationErrorKind.COMMAND_PLACEHOLDER_WITHOUT_ENDPOINT,
                    sync=self.slug,
                    placeholder=placeholder,
                    field=placeholder.strip("{}"),
                )
        if shared := sorted({*self.credentials} & {*self.config_files}):
            raise config_error(
                ConfigValidationErrorKind.COMMAND_SHARED_VARIABLE,
                sync=self.slug,
                variables=shared,
            )
        return self


SyncConfig = Annotated[
    RsyncSyncConfig
    | GitSyncConfig
    | ForgeSyncConfig
    | RcloneSyncConfig
    | ResticSyncConfig
    | BorgSyncConfig
    | DatabaseSyncConfig
    | CommandSyncConfig
    | InPlaceSnapshotSyncConfig,
    Field(discriminator="type"),
]
"""Any sync, whichever engine moves its data."""


def sync_models() -> tuple[type[BaseSyncConfig], ...]:
    """Return the model of each type of sync."""
    union, _ = get_args(SyncConfig)
    return tuple(
        model
        for model in get_args(union)
        if isinstance(model, type) and issubclass(model, BaseSyncConfig)
    )


def sync_types_between(source: EndKind, destination: EndKind) -> tuple[str, ...]:
    """Return the types of sync that go from *source* to *destination*."""
    return tuple(
        str(engine.model_fields["type"].default)
        for engine in sync_models()
        if any(route.connects(source, destination) for route in engine.routes)
    )
