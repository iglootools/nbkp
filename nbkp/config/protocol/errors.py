"""
Stable error codes for the config validators nbkp owns.

Validators raise :func:`config_error` instead of a bare ``ValueError`` so that
each failure surfaces in ``ValidationError.errors()`` with a machine-readable
``type`` (one of :class:`ConfigValidationErrorKind`) and the facts that explain it
as its ``ctx``. Callers and tests branch on the code and read the facts; the
sentence users see is worded by ``nbkp.config.output``.
"""

from enum import StrEnum

from pydantic_core import PydanticCustomError


class ConfigValidationErrorKind(StrEnum):
    """``type`` of the pydantic errors raised by nbkp's config validators."""

    UNKNOWN_REFERENCE = "unknown-reference"
    SLUG_MISMATCH = "slug-mismatch"
    RESERVED_SLUG = "reserved-slug"
    CIRCULAR_EXTENDS = "circular-extends"
    CIRCULAR_PROXY_JUMP = "circular-proxy-jump"
    MUTUALLY_EXCLUSIVE = "mutually-exclusive"
    DUPLICATE_ENDPOINT_LOCATION = "duplicate-endpoint-location"
    NESTED_ENDPOINT = "nested-endpoint"
    INVALID_SUBDIR = "invalid-subdir"
    SELF_SYNC = "self-sync"
    SYNC_WITHOUT_ENDPOINT = "sync-without-endpoint"
    COMMAND_PLACEHOLDER_WITHOUT_ENDPOINT = "command-placeholder-without-endpoint"
    SYNC_ACROSS_HOSTS = "sync-across-hosts"
    CREDENTIALS_ON_REMOTE = "credentials-on-remote"
    HARD_LINK_DESTINATION = "hard-link-destination"
    INVALID_GIT_URL = "invalid-git-url"
    GIT_URL_WITH_PASSWORD = "git-url-with-password"  # noqa: S105 -- an error kind, not a secret
    GIT_WHAT_TO_MIRROR = "git-what-to-mirror"
    GIT_EXCLUDE_WITHOUT_SOURCE = "git-exclude-without-source"
    GIT_SHARED_MIRROR = "git-shared-mirror"
    GITHUB_WHOSE_REPOSITORIES = "github-whose-repositories"
    SERVICE_TYPE = "service-type"
    RCLONE_DIRECTION = "rclone-direction"
    RCLONE_SHARED_PATH = "rclone-shared-path"
    INVALID_RCLONE_PATH = "invalid-rclone-path"
    INVALID_RCLONE_OPTION = "invalid-rclone-option"
    RESERVED_RCLONE_OPTION = "reserved-rclone-option"
    DATABASE_WHAT_TO_DUMP = "database-what-to-dump"
    INVALID_DATABASE_NAME = "invalid-database-name"
    GIT_CREDENTIAL_SERVER = "git-credential-server"
    SHARED_DESTINATION = "shared-destination"
    CYCLIC_DEPENDENCY = "cyclic-dependency"
    CROSS_SERVER_SYNC = "cross-server-sync"
    REMOTE_MERGE_FILTER = "remote-merge-filter"
    CREDENTIAL_COMMAND_REQUIRED = "credential-command-required"
    CREDENTIAL_COMMAND_PLACEHOLDER = "credential-command-placeholder"
    PASSPHRASE_ENV_VAR_COLLISION = "passphrase-env-var-collision"  # noqa: S105 -- an error kind, not a secret
    PATH_REQUIRED = "path-required"
    RELATIVE_PATH = "relative-path"
    INVALID_FILTER = "invalid-filter"
    FILTERS_NOT_A_LIST = "filters-not-a-list"
    UNKNOWN_DIR_MERGE_OPTION = "unknown-dir-merge-option"


class ReferenceKind(StrEnum):
    """What an ``unknown-reference`` error's entry refers to by slug."""

    EXTENDS = "extends"
    """An endpoint's ``extends`` parent."""
    PROXY_JUMP = "proxy-jump"
    """An SSH endpoint's proxy-jump hop."""
    SSH_ENDPOINT = "ssh-endpoint"
    """A remote volume's SSH endpoint."""
    VOLUME = "volume"
    """A sync endpoint's volume."""
    SERVICE = "service"
    """The service a sync talks to."""
    SOURCE = "source"
    """A sync's source endpoint."""
    DESTINATION = "destination"
    """A sync's destination endpoint."""


def config_error(
    code: ConfigValidationErrorKind,
    **context: object,
) -> PydanticCustomError:
    """
    Build a validation error of kind *code* carrying *context*, the facts behind it.

    The message template is the code itself: ``nbkp.config.output`` words each kind
    from its context, so ``str()`` of the error is only a fallback.
    """
    return PydanticCustomError(code.value, code.value, context)
