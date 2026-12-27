"""The pydantic schema of the nbkp config file."""

from nbkp.config.protocol.base import ConfigModel, Slug
from nbkp.config.protocol.config import (
    PASSPHRASE_ENV_PREFIX,
    Config,
    CredentialProvider,
    passphrase_env_var,
)
from nbkp.config.protocol.database import DatabaseSyncConfig
from nbkp.config.protocol.errors import ConfigValidationErrorKind, ReferenceKind
from nbkp.config.protocol.git import GitSyncConfig
from nbkp.config.protocol.github import GithubSyncConfig
from nbkp.config.protocol.rclone import RcloneSyncConfig
from nbkp.config.protocol.service import (
    DatabaseService,
    GithubService,
    RcloneService,
    SecretFallback,
)
from nbkp.config.protocol.ssh_endpoint import (
    DEFAULT_SSH_PORT,
    LOCAL_HOST_SLUG,
    SshConnectionOptions,
    SshEndpoint,
)
from nbkp.config.protocol.sync import (
    DESTINATION_PLACEHOLDER,
    SOURCE_PLACEHOLDER,
    BaseSyncConfig,
    CommandSyncConfig,
    HostSyncConfig,
    RsyncOptions,
    RsyncSyncConfig,
    SyncConfig,
    sync_predecessors,
)
from nbkp.config.protocol.sync_endpoint import (
    SnapshotEngine,
    SnapshotMode,
    SnapshotsConfig,
    SyncEndpoint,
)
from nbkp.config.protocol.volume import (
    ApfsMountConfig,
    BaseMountConfig,
    DiskImageMountConfig,
    EncryptionConfig,
    ImageLocation,
    LocalVolume,
    LuksEncryptionConfig,
    MountConfig,
    MountEngineName,
    RemoteVolume,
    UdisksMountConfig,
    UmountPolicy,
    VeraCryptEncryptionConfig,
    VeraCryptMountConfig,
    Volume,
    image_location,
    image_of,
    join_subdir,
    resolve_endpoint_path,
)

__all__ = [
    "DEFAULT_SSH_PORT",
    "DESTINATION_PLACEHOLDER",
    "LOCAL_HOST_SLUG",
    "PASSPHRASE_ENV_PREFIX",
    "SOURCE_PLACEHOLDER",
    "ApfsMountConfig",
    "BaseMountConfig",
    "BaseSyncConfig",
    "CommandSyncConfig",
    "Config",
    "ConfigModel",
    "ConfigValidationErrorKind",
    "CredentialProvider",
    "DatabaseService",
    "DatabaseSyncConfig",
    "DiskImageMountConfig",
    "EncryptionConfig",
    "GitSyncConfig",
    "GithubService",
    "GithubSyncConfig",
    "HostSyncConfig",
    "ImageLocation",
    "LocalVolume",
    "LuksEncryptionConfig",
    "MountConfig",
    "MountEngineName",
    "RcloneService",
    "RcloneSyncConfig",
    "ReferenceKind",
    "RemoteVolume",
    "RsyncOptions",
    "RsyncSyncConfig",
    "SecretFallback",
    "Slug",
    "SnapshotEngine",
    "SnapshotMode",
    "SnapshotsConfig",
    "SshConnectionOptions",
    "SshEndpoint",
    "SyncConfig",
    "SyncEndpoint",
    "UdisksMountConfig",
    "UmountPolicy",
    "VeraCryptEncryptionConfig",
    "VeraCryptMountConfig",
    "Volume",
    "image_location",
    "image_of",
    "join_subdir",
    "passphrase_env_var",
    "resolve_endpoint_path",
    "sync_predecessors",
]
