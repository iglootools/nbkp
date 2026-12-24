"""The config models of a sync and its rsync options and filter rules."""

import re
from collections.abc import Mapping
from pathlib import Path
from typing import Annotated, Any, Literal, override

from pydantic import Field, field_validator, model_validator
from pydantic_core import PydanticCustomError

from nbkp.config.protocol.base import ConfigModel, Slug, is_raw_mapping, is_raw_sequence
from nbkp.config.protocol.errors import ConfigValidationErrorKind, config_error

VanishedFiles = Literal["fail", "warn"]
"""What a sync does when files vanish from its source while rsync transfers it."""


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
            " (`--filter=H .nbkp-*`, `--filter=P .nbkp-*`) are always kept"
        ),
    )
    extra_options: list[str] = Field(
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
            return [item]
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


class BaseSyncConfig(ConfigModel):
    """
    What every sync has, whichever engine moves its data.

    A sync has a source, a destination or both; its engine says which.
    """

    slug: Slug
    source: str | None = Field(
        default=None,
        min_length=1,
        description="Source sync endpoint slug",
    )
    destination: str | None = Field(
        default=None,
        min_length=1,
        description="Destination sync endpoint slug",
    )
    enabled: bool = Field(default=True, description="Whether this sync is active")

    @property
    def endpoint_slugs(self) -> tuple[str, ...]:
        """Return the slugs of the sync endpoints this sync uses, source first."""
        return tuple(s for s in (self.source, self.destination) if s is not None)

    @property
    def credential_ids(self) -> tuple[str, ...]:
        """Return the ids of the credentials the engine needs, each once."""
        return ()


class RsyncSyncConfig(BaseSyncConfig):
    """
    A sync that runs rsync from a source to a destination sync endpoint.

    ``filters`` holds rsync filter rules once validated: the config's
    ``include``/``exclude``/``merge``/``dir-merge`` entries are translated into
    rule strings.
    """

    type: Literal["rsync"] = Field(
        default="rsync",
        description="What moves the data: `rsync`, the default, or `command`",
    )
    source: str = Field(..., min_length=1, description="Source sync endpoint slug")
    destination: str = Field(
        ...,
        min_length=1,
        description="Destination sync endpoint slug",
    )
    rsync_options: RsyncOptions = Field(
        default_factory=RsyncOptions,
        description="Rsync flag configuration",
    )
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


_EnvVarName = Annotated[str, Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")]


class HostSyncConfig(BaseSyncConfig):
    """
    What the syncs whose engine is not rsync have in common.

    The engine runs on one host, the one that holds the endpoints, and may need
    credentials for something outside the volumes.
    """

    allow_remote: bool = Field(
        default=False,
        description=(
            "Allow the sync's credentials to be sent to a remote host, when that is"
            " where its volumes are. Without it, such a sync is refused"
        ),
    )


class CommandSyncConfig(HostSyncConfig):
    """
    A sync that runs a command of the user's, for a tool nbkp has no engine for.

    nbkp cannot tell what the command does. It runs it on the host that holds the
    endpoints, and handles what surrounds it: availability, order, snapshots, reports.
    """

    type: Literal["command"] = Field(
        default="command",
        description="What moves the data: a command of yours",
    )
    source: str | None = Field(
        default=None,
        min_length=1,
        description=(
            "Sync endpoint the command reads."
            " Optional, but the sync needs a source or a destination"
        ),
    )
    destination: str | None = Field(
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
    credentials: dict[_EnvVarName, Annotated[str, Field(min_length=1)]] = Field(
        default_factory=dict,
        description=(
            "Secrets `command` gets as environment variables: the name of each"
            " variable, and the id its secret has in the `credential-provider`, such as"
            " `{DAV_PASSWORD: dav-password}`"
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
    def credential_ids(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(self.credentials.values()))

    @model_validator(mode="after")
    def validate_endpoints(self) -> CommandSyncConfig:
        """Check that the sync has an endpoint, and each one its placeholders name."""
        if not self.endpoint_slugs:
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
        return self


SyncConfig = Annotated[
    RsyncSyncConfig | CommandSyncConfig,
    Field(discriminator="type"),
]
"""Any sync, whichever engine moves its data."""


def sync_predecessors(
    syncs: Mapping[str, SyncConfig],
) -> dict[str, set[str]]:
    """
    Direct upstream syncs for each sync slug.

    A sync B depends on sync A when A's destination endpoint
    slug matches B's source endpoint slug.
    """
    return {
        sync_slug: {
            writer
            for writer, upstream in syncs.items()
            if upstream.destination is not None
            and upstream.destination == sync.source
            and writer != sync_slug
        }
        for sync_slug, sync in syncs.items()
    }
