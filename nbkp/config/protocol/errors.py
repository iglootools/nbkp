"""
Stable error codes for the config validators nbkp owns.

Validators raise :func:`config_error` instead of a bare ``ValueError`` so that
each failure surfaces in ``ValidationError.errors()`` with a machine-readable
``type`` (one of :class:`ConfigValidationErrorKind`) and the facts that explain it
as its ``ctx``. Callers and tests branch on the code and read the facts; the
sentence users see is worded by ``nbkp.config.output``.
"""

from enum import StrEnum, auto

from pydantic_core import PydanticCustomError


class ConfigValidationErrorKind(StrEnum):
    """``type`` of the pydantic errors raised by nbkp's config validators."""

    UNKNOWN_REFERENCE = auto()
    SLUG_MISMATCH = auto()
    RESERVED_SLUG = auto()
    CIRCULAR_EXTENDS = auto()
    CIRCULAR_PROXY_JUMP = auto()
    MUTUALLY_EXCLUSIVE = auto()
    DUPLICATE_ENDPOINT_LOCATION = auto()
    NESTED_ENDPOINT = auto()
    INVALID_SUBDIR = auto()
    RETENTION_WITHOUT_RULE = auto()
    RETENTION_RULE_OF_ANOTHER_TOOL = auto()
    RESTIC_WITHIN_IN_WEEKS = auto()
    TWO_KINDS_OF_SNAPSHOTS = auto()
    IN_PLACE_SNAPSHOTS_SLUG_TAKEN = auto()
    IN_PLACE_SNAPSHOTS_NOT_HIDDEN = auto()
    IN_PLACE_SNAPSHOTS_OVERLAP = auto()
    DERIVED_SYNC_TYPE = auto()
    SELF_SYNC = auto()
    SYNC_WITHOUT_ENDPOINT = auto()
    COMMAND_PLACEHOLDER_WITHOUT_ENDPOINT = auto()
    COMMAND_SHARED_VARIABLE = auto()
    SYNC_ACROSS_HOSTS = auto()
    CREDENTIALS_ON_REMOTE = auto()
    CONFIG_FILES_ON_REMOTE = auto()
    HARD_LINK_DESTINATION = auto()
    INVALID_GIT_URL = auto()
    GIT_LOCAL_PATH = auto()
    GIT_URL_WITH_PASSWORD = auto()
    GIT_WHAT_TO_MIRROR = auto()
    GIT_EXCLUDE_WITHOUT_SOURCE = auto()
    GIT_SHARED_MIRROR = auto()
    FORGE_WHOSE_REPOSITORIES = auto()
    FORGE_FLAT_OWNERS = auto()
    FORGE_NESTED_OWNER = auto()
    UNSUPPORTED_ROUTE = auto()
    SHARED_SLUG = auto()
    RCLONE_SUBDIR_OF_SERVICE = auto()
    RCLONE_SHARED_PATH = auto()
    RCLONE_SHARES_NO_FOLDER = auto()
    RCLONE_READ_ONLY = auto()
    RCLONE_SEND_INCOMPLETE = auto()
    INVALID_RCLONE_PATH = auto()
    INVALID_RCLONE_OPTION = auto()
    RESERVED_RCLONE_OPTION = auto()
    REPOSITORY_PLACE = auto()
    REPOSITORY_LOCAL_PATH = auto()
    REPOSITORY_WITH_SNAPSHOTS = auto()
    BORG_URL_WITH_PASSWORD = auto()
    RESERVED_BORG_VARIABLE = auto()
    INVALID_BORG_OPTION = auto()
    RESERVED_BORG_OPTION = auto()
    BORG_RULE_WITHOUT_EFFECT = auto()
    RESTIC_URL_WITH_PASSWORD = auto()
    RESERVED_RESTIC_VARIABLE = auto()
    INVALID_RESTIC_OPTION = auto()
    RESERVED_RESTIC_OPTION = auto()
    DATABASE_WHAT_TO_DUMP = auto()
    INVALID_DATABASE_NAME = auto()
    GIT_CREDENTIAL_SERVER = auto()
    SHARED_DESTINATION = auto()
    CYCLIC_DEPENDENCY = auto()
    CROSS_SERVER_SYNC = auto()
    REMOTE_MERGE_FILTER = auto()
    CREDENTIAL_COMMAND_REQUIRED = auto()
    CREDENTIAL_COMMAND_PLACEHOLDER = auto()
    PASSPHRASE_ENV_VAR_COLLISION = auto()
    PATH_REQUIRED = auto()
    PATH_REQUIRED_BY_ENGINE = auto()
    RELATIVE_PATH = auto()
    RELATIVE_IMAGE = auto()
    RELATIVE_FOLDER = auto()
    UNSUPPORTED_DISK_IMAGE = auto()
    DEVICE_UUID_REQUIRED = auto()
    PARTITION_UUID_UNUSED = auto()
    SHORT_DEVICE_UUID = auto()
    VERACRYPT_LOCATION = auto()
    ENCRYPTION_TYPE_REQUIRED = auto()
    MACOS_ENGINE_ON_REMOTE = auto()
    SAME_IMAGE_VOLUME = auto()
    CIRCULAR_IMAGES = auto()
    ON_VOLUME_WITHOUT_IMAGE = auto()
    ON_VOLUME_OF_OTHER_HOST = auto()
    LOGICAL_VOLUME_LOCATION = auto()
    INNER_VOLUME_LOCATION = auto()
    RELATIVE_DISK = auto()
    DRIVE_OF_IMAGE = auto()
    APFS_VOLUME_UUID_REQUIRED = auto()
    ENCRYPTION_LABEL_UNUSED = auto()
    INVALID_FILTER = auto()
    CLEARING_FILTER = auto()
    FILTERS_NOT_A_LIST = auto()
    UNKNOWN_DIR_MERGE_OPTION = auto()


class ReferenceKind(StrEnum):
    """What an ``unknown-reference`` error's entry refers to by slug."""

    EXTENDS = auto()
    """An endpoint's ``extends`` parent."""
    PROXY_JUMP = auto()
    """An SSH endpoint's proxy-jump hop."""
    SSH_ENDPOINT = auto()
    """A remote volume's SSH endpoint."""
    VOLUME = auto()
    """A sync endpoint's volume."""
    ON_VOLUME = auto()
    """The volume that a disk image is on."""
    SYNC_ENDPOINT = auto()
    """The sync endpoint that holds the repository of a service."""
    SOURCE = auto()
    """A sync's source, a sync endpoint or a service."""
    DESTINATION = auto()
    """A sync's destination, a sync endpoint or a service."""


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
