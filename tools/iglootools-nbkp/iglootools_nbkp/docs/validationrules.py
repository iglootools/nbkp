"""
The tables of docs/config-reference.md that list the code of each config error.

:func:`generate_rules` fails on a kind that has no rule here, so the lint of the
reference fails until a new kind is documented.
"""

from collections.abc import Mapping

from iglootools.api import render_table

from nbkp.config.protocol.errors import ConfigValidationErrorKind as Kind
from nbkp.kebab import kebab

_RULES: Mapping[str, Mapping[Kind, str]] = {
    "Slugs and references": {
        Kind.UNKNOWN_REFERENCE: "A slug names an entry that exists",
        Kind.SLUG_MISMATCH: "An entry's `slug` is the key it is declared under",
        Kind.RESERVED_SLUG: "No SSH endpoint is named `localhost`",
        Kind.MUTUALLY_EXCLUSIVE: (
            "An SSH endpoint has one of `proxy-jump` and `proxy-jumps`, and one of"
            " `location` and `locations`"
        ),
        Kind.CIRCULAR_EXTENDS: "No SSH endpoint extends itself through others",
        Kind.CIRCULAR_PROXY_JUMP: "No SSH endpoint is reached through itself",
    },
    "Credentials": {
        Kind.CREDENTIAL_COMMAND_REQUIRED: (
            "`credential-provider: command` has a `credential-command`"
        ),
        Kind.CREDENTIAL_COMMAND_PLACEHOLDER: "`credential-command` contains `{id}`",
        Kind.PASSPHRASE_ENV_VAR_COLLISION: (
            "With `credential-provider: env`, each id reads a variable of its own"
        ),
        Kind.CREDENTIALS_ON_REMOTE: (
            "A sync that sends a credential to a remote host has `allow-remote: true`"
        ),
    },
    "Volumes": {
        Kind.PATH_REQUIRED: "A volume without a `mount` section has a `path`",
        Kind.PATH_REQUIRED_BY_ENGINE: (
            "So does one with `engine: gocryptfs` or `fscrypt`"
        ),
        Kind.RELATIVE_PATH: (
            "A local volume's `path` is absolute, once `~` is expanded"
        ),
        Kind.RELATIVE_IMAGE: "`image` is an absolute path, without `~`",
        Kind.RELATIVE_FOLDER: "So is `encrypted-dir`",
        Kind.RELATIVE_DISK: "So is the `disk` of a `drive`",
        Kind.ENCRYPTION_TYPE_REQUIRED: "`encryption` has a `type`",
        Kind.MACOS_ENGINE_ON_REMOTE: (
            "`apfs`, `disk-image` and `veracrypt` are for local volumes"
        ),
        Kind.DEVICE_UUID_REQUIRED: (
            "A `udisks` volume has a `device-uuid`, or a `partition-uuid` when it has"
            " no UUID of its own, or a `drive` that says where it is to be"
        ),
        Kind.PARTITION_UUID_UNUSED: (
            "`partition-uuid` is not given along with a `device-uuid`"
        ),
        Kind.SHORT_DEVICE_UUID: (
            "A short `device-uuid`, such as `1234-ABCD`, is that of a volume without"
            " encryption whose `drive` has `filesystem: exfat`"
        ),
        Kind.VERACRYPT_LOCATION: (
            "A VeraCrypt volume has an `image`, a `partition-uuid` or both, and no"
            " `device-uuid`"
        ),
        Kind.LOGICAL_VOLUME_LOCATION: (
            "Without encryption, `logical-volume` is for LVM in an `image`"
        ),
        Kind.INNER_VOLUME_LOCATION: (
            "`volume-uuid` is for a partition inside an encrypted volume"
        ),
        Kind.APFS_VOLUME_UUID_REQUIRED: (
            "An `apfs` volume has a `volume-uuid`, or a `drive` when it is still to be"
            " created"
        ),
        Kind.UNSUPPORTED_DISK_IMAGE: (
            "An encrypted image on macOS is no `.sparseimage`, which macOS cannot"
            " attach"
        ),
        Kind.DRIVE_OF_IMAGE: "The `drive` of a volume with an `image` has no `disk`",
        Kind.ENCRYPTION_LABEL_UNUSED: "`encryption-label` is for LUKS volumes",
        Kind.SAME_IMAGE_VOLUME: "No two volumes are the same one of an image",
        Kind.ON_VOLUME_WITHOUT_IMAGE: "`on-volume` comes with an `image`",
        Kind.ON_VOLUME_OF_OTHER_HOST: (
            "A volume stored on another one is on the same host"
        ),
        Kind.CIRCULAR_IMAGES: "No volume is stored on itself through others",
    },
    "Sync endpoints and snapshots": {
        Kind.DUPLICATE_ENDPOINT_LOCATION: (
            "Each sync endpoint has a `(volume, subdir)` of its own"
        ),
        Kind.NESTED_ENDPOINT: "No sync endpoint is inside another one",
        Kind.INVALID_SUBDIR: "A `subdir` has no `..` segment",
        Kind.RETENTION_WITHOUT_RULE: "`retention-rules` has at least one rule",
        Kind.RETENTION_RULE_OF_ANOTHER_TOOL: (
            "`retention-rules` only has rules of the tool that applies them"
        ),
        Kind.TWO_KINDS_OF_SNAPSHOTS: (
            "A sync endpoint has one of `snapshots` and `in-place-snapshots`"
        ),
        Kind.IN_PLACE_SNAPSHOTS_SLUG_TAKEN: (
            "No entry has the name that nbkp gives to the in-place snapshots of an"
            " endpoint"
        ),
        Kind.IN_PLACE_SNAPSHOTS_NOT_HIDDEN: (
            "For an endpoint that is a whole volume, the `directory` of its in-place"
            " snapshots starts with `.nbkp-`"
        ),
        Kind.IN_PLACE_SNAPSHOTS_OVERLAP: (
            "The `directory` of in-place snapshots overlaps no sync endpoint"
        ),
    },
    "Syncs": {
        Kind.SELF_SYNC: "A sync's source and destination differ",
        Kind.SHARED_DESTINATION: (
            "An endpoint is the destination of one sync at most, but for a repository:"
            " several syncs can back up to it"
        ),
        Kind.CYCLIC_DEPENDENCY: "Syncs do not depend on each other in a cycle",
        Kind.CROSS_SERVER_SYNC: (
            "The two volumes of a remote-to-remote sync have the same SSH endpoints, in"
            " the same order"
        ),
        Kind.SYNC_ACROSS_HOSTS: (
            "Any sync but an rsync one has both of its endpoints on one host"
        ),
        Kind.HARD_LINK_DESTINATION: (
            "No command sync or rclone import writes into hard-link snapshots"
        ),
        Kind.SHARED_SLUG: "No service has the name of a sync endpoint",
        Kind.UNSUPPORTED_ROUTE: (
            "A sync goes from a kind of source to a kind of destination that its type"
            " [connects](#what-each-type-of-sync-copies)"
        ),
        Kind.DERIVED_SYNC_TYPE: (
            "No sync has the type `in-place-snapshot`, which only nbkp uses"
        ),
    },
    "Rsync syncs": {
        Kind.FILTERS_NOT_A_LIST: "`filters` is a list, even for one rule",
        Kind.INVALID_FILTER: (
            "A filter is a string, or has exactly one of `include`, `exclude`, `merge`"
            " and `dir-merge`"
        ),
        Kind.UNKNOWN_DIR_MERGE_OPTION: "`dir-merge` has only the options listed above",
        Kind.CLEARING_FILTER: (
            "No filter clears those before it, since some protect the sentinels"
        ),
        Kind.REMOTE_MERGE_FILTER: "A remote-to-remote sync reads no filter file",
    },
    "Command syncs": {
        Kind.COMMAND_SHARED_VARIABLE: (
            "`credentials` and `config-files` have no variable in common"
        ),
        Kind.CONFIG_FILES_ON_REMOTE: (
            "A sync that sends `config-files` to a remote host has `allow-remote: true`"
        ),
        Kind.SYNC_WITHOUT_ENDPOINT: "The sync has a source, a destination or both",
        Kind.COMMAND_PLACEHOLDER_WITHOUT_ENDPOINT: (
            "`{source}` and `{destination}` are for endpoints that the sync has"
        ),
    },
    "Git and forge syncs": {
        Kind.GIT_WHAT_TO_MIRROR: (
            "A git sync has `repositories` or a `source`, not both"
        ),
        Kind.GIT_EXCLUDE_WITHOUT_SOURCE: "`exclude` comes with a `source`",
        Kind.INVALID_GIT_URL: "Each of `repositories` is the URL of a git repository",
        Kind.GIT_LOCAL_PATH: (
            "None of `repositories` is a directory of the host that runs the sync: the"
            " sync has a `source` instead"
        ),
        Kind.GIT_URL_WITH_PASSWORD: "No URL has a password in it",
        Kind.GIT_CREDENTIAL_SERVER: (
            "`credential-id` comes with `repositories` that are all `https://`, on one"
            " server"
        ),
        Kind.GIT_SHARED_MIRROR: "No two repositories have the same mirror",
        Kind.FORGE_WHOSE_REPOSITORIES: (
            "A forge sync has `owners`, or its service a `credential-id`"
        ),
        Kind.FORGE_FLAT_OWNERS: "`layout: flat` has one owner at most",
        Kind.FORGE_NESTED_OWNER: (
            "An owner inside another, as `group/subgroup`, is on GitLab"
        ),
    },
    "rclone syncs": {
        Kind.RCLONE_SUBDIR_OF_SERVICE: (
            "`source-subdir` is for a `source` that is a sync endpoint"
        ),
        Kind.RCLONE_SEND_INCOMPLETE: (
            "`send-config-file` comes with a `config-file` and a `credential-id`"
        ),
        Kind.RCLONE_SHARED_PATH: "No export writes to a folder below that of another",
        Kind.RCLONE_SHARES_NO_FOLDER: (
            "`unsafe-share-folder-with` is for an export, and names other ones"
        ),
        Kind.RCLONE_READ_ONLY: "No sync writes to a service that is `read-only`",
        Kind.INVALID_RCLONE_PATH: (
            "A path has no `.` or `..` segment, and no character that cannot be shown"
        ),
        Kind.INVALID_RCLONE_OPTION: "An option is `--name` or `--name=value`",
        Kind.RESERVED_RCLONE_OPTION: (
            "No option is one that nbkp sets, or that could delete what nbkp needs"
        ),
    },
    "Repositories": {
        Kind.REPOSITORY_PLACE: (
            "A service has either a `repository` or a `sync-endpoint`, not both"
        ),
        Kind.REPOSITORY_LOCAL_PATH: (
            "A `repository` is a remote address: a `sync-endpoint` names the place of"
            " one on a volume"
        ),
        Kind.REPOSITORY_WITH_SNAPSHOTS: (
            "The `sync-endpoint` of a repository has no `snapshots`"
        ),
    },
    "Borg syncs": {
        Kind.BORG_URL_WITH_PASSWORD: (
            "No password or key is in the address of a repository: `credentials` has"
            " its id"
        ),
        Kind.RESERVED_BORG_VARIABLE: (
            "No variable of `credentials` starts with `BORG_`: nbkp sets those"
        ),
        Kind.INVALID_BORG_OPTION: "An option is `--name` or `--name=value`",
        Kind.BORG_RULE_WITHOUT_EFFECT: (
            "No rule of `retention-rules` comes after one that is `all`"
        ),
        Kind.RESERVED_BORG_OPTION: (
            "No option is one that nbkp sets, or that would choose other files, nor the"
            " start of such a name, which Borg takes for the whole of it"
        ),
    },
    "restic syncs": {
        Kind.RESTIC_URL_WITH_PASSWORD: (
            "No password is in the address of a repository: `credentials` has its id"
        ),
        Kind.RESERVED_RESTIC_VARIABLE: (
            "No variable of `credentials` is one that nbkp sets, or that changes which"
            " repository restic opens, or how"
        ),
        Kind.INVALID_RESTIC_OPTION: "An option is `--name` or `--name=value`",
        Kind.RESTIC_WITHIN_IN_WEEKS: "`within` is not in weeks",
        Kind.RESERVED_RESTIC_OPTION: (
            "No option is one that nbkp sets, or that would undo a protection, such as"
            " the encryption"
        ),
    },
    "Database syncs": {
        Kind.DATABASE_WHAT_TO_DUMP: (
            "A sync whose `source` is a sync endpoint lists the `databases` there"
        ),
        Kind.INVALID_DATABASE_NAME: (
            "The name of a database can be that of a file: no `/`, and no `.` at the"
            " start. For SQLite, it is the path of a file below `source`"
        ),
    },
}


def generate_rules() -> str:
    """Return a table for each group of rules: the code of an error, and its rule."""
    documented = {kind for rules in _RULES.values() for kind in rules}
    if missing := set(Kind) - documented:
        message = f"config errors without a rule in the reference: {sorted(missing)}"
        raise ValueError(message)
    return "\n\n".join(
        f"#### {group}\n\n"
        + render_table(
            ("Code", "Rule"),
            ((f"`{kebab(kind)}`", rule) for kind, rule in rules.items()),
        )
        for group, rules in _RULES.items()
    )
