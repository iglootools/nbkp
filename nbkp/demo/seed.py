"""
Seeding a demo directory: a config, sample data and, optionally, containers.

The demo runs nbkp against local volumes and, with Docker, a bastion and a
storage container reached over SSH, optionally with a LUKS-encrypted volume and the
parts of :mod:`nbkp.demo.graph`.
"""

import shlex
import subprocess
import sys
import tempfile
from collections.abc import Callable, Collection, Generator, Sequence
from contextlib import AbstractContextManager, contextmanager, nullcontext
from dataclasses import dataclass
from enum import StrEnum, auto
from importlib.util import find_spec
from pathlib import Path

from pydantic import BaseModel, ConfigDict, SecretStr

from nbkp.config import (
    Config,
    CredentialProvider,
    LocalVolume,
    RetentionConfig,
    RsyncOptions,
    SshEndpoint,
    VolumeSlug,
)
from nbkp.config.testkit import write_config
from nbkp.credentials import CredentialFn, no_credential_fn
from nbkp.demo.graph import (
    DriveUuids,
    GraphPart,
    borg_repository,
    extend_chain_config,
    restic_repository,
    without_btrfs,
    without_wrong_drive,
)
from nbkp.demo.hosts import (
    create_borg_repository,
    create_drives,
    create_restic_repository,
    mix_up_drive_folders,
    mix_up_drives,
    start_database_server,
    start_forgejo,
    start_git_server,
    start_s3_server,
)
from nbkp.disks import (
    MountResult,
    UdisksFeature,
    UmountResult,
    apply_effective_paths,
    build_mount_observations,
    generate_polkit_rules,
    mount_phase,
    umount_volumes,
)
from nbkp.identity.folders import (
    FolderInitKind,
    FolderSetup,
    init_folders,
)
from nbkp.identity.scope import scope_of
from nbkp.kebab import kebab
from nbkp.lockfile import Lock
from nbkp.policy import Severity
from nbkp.preflight import probe_filesystem_type, probe_reflink_support
from nbkp.remote.dispatch import VolumeCommandRunner, run_on_volume
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.remote.errors import describe_error, ssh_connection_errors
from nbkp.remote.resolution import SshConfigError, resolve_all_endpoints
from nbkp.remote.testkit.constants import (
    BASTION_CONTAINER_NAME,
    DOCKER_DIR,
    FORGEJO_PORT,
    LUKS_PASSPHRASE,
    STORAGE_CONTAINER_NAME,
)
from nbkp.remote.testkit.errors import DockerError, DockerErrorKind
from nbkp.sync.testkit.seed import (
    build_chain_config,
    build_local_chain_config,
    create_seed_sentinels,
    seed_volume,
)

# The 'docker' extra is optional; seed_demo(docker=True) reports it through
# _check_docker(base_dir, has_docker) before anything here resolves these lazy names.
lazy from nbkp.remote.testkit.docker import (
    SEED_SSH_DIR,
    build_docker_image,
    check_docker,
    create_docker_network,
    create_test_ssh_endpoint,
    forgejo_url,
    generate_ssh_keypair,
    read_luks_metadata,
    ssh_run,
    start_bastion_container,
    start_storage_container,
    start_unprivileged_storage_container,
    wait_for_ssh,
)

RETENTION_RULES = RetentionConfig(last=5)

_HAS_DOCKER = find_spec("docker") is not None

# What the demo config gives the `command` credential provider: it prints the
# demo passphrase whatever the {id}, which sh receives as $0 and ignores.
DEMO_CREDENTIAL_COMMAND = [
    "sh",
    "-c",
    f"printf '%s\\n' {shlex.quote(LUKS_PASSPHRASE)}",
    "{id}",
]


class SeedErrorKind(StrEnum):
    """Why seeding the demo failed: the ``kind`` of a :class:`SeedError`."""

    DOCKER_EXTRA_MISSING = auto()
    DOCKER_UNAVAILABLE = auto()
    DOCKER_DIR_MISSING = auto()
    DOCKER_FAILED = auto()
    SSH_NOT_READY = auto()
    REMOTE_COMMAND_FAILED = auto()
    STORAGE_SETUP_FAILED = auto()
    MOUNT_FAILED = auto()
    UMOUNT_FAILED = auto()
    FILE_OPERATION_FAILED = auto()
    SEED_DIR_REUSED = auto()
    SSH_FAILED = auto()
    SSH_CONFIG_INVALID = auto()


# Raised before any container starts.
_PREREQUISITE_KINDS = frozenset(
    {
        SeedErrorKind.DOCKER_EXTRA_MISSING,
        SeedErrorKind.DOCKER_UNAVAILABLE,
        SeedErrorKind.DOCKER_DIR_MISSING,
        SeedErrorKind.SEED_DIR_REUSED,
    },
)


class SeedError(Exception):
    """
    *detail* is the failing tool's message, or the missing path.

    *result* is the failed mount or umount, for the ``mount-failed`` and
    ``umount-failed`` kinds: the CLI renders the message from it.
    """

    def __init__(
        self,
        kind: SeedErrorKind,
        detail: str = "",
        *,
        result: MountResult | UmountResult | None = None,
    ) -> None:
        """Build the error from its kind and the detail that explains it."""
        super().__init__(f"{kebab(kind)}: {detail}" if detail else kebab(kind))
        self.kind = kind
        self.detail = detail
        self.result = result

    @property
    def may_leave_containers(self) -> bool:
        """Whether the demo containers may have started before the failure."""
        return self.kind not in _PREREQUISITE_KINDS


class SeedResult(BaseModel):
    """
    What a seed produced: its directory, that of its config files, and what they hold.

    *script_config_dir* is that of a config with the chain of rsync syncs alone, for
    ``nbkp sh``, which supports no other.

    The container SSH ports are set only when the demo started containers.
    """

    model_config = ConfigDict(frozen=True)

    base_dir: Path
    config_dir: Path
    script_config_dir: Path
    config: Config
    bastion_port: int | None = None
    storage_port: int | None = None


@dataclass(frozen=True)
class SeedStep:
    """
    *running* is shown while the step runs, *done* is its result line.

    *planned* is what ``--dry-run`` says the step would do.
    """

    running: str
    done: str
    planned: str


_BUILD_IMAGE = SeedStep(
    "Building Docker image...",
    "build Docker image",
    "build the Docker image",
)
_CREATE_NETWORK = SeedStep(
    "Creating Docker network...",
    "create Docker network",
    "create the Docker network",
)
_START_BASTION = SeedStep(
    "Starting bastion container...",
    "start bastion container",
    "start the bastion container",
)
_WAIT_BASTION = SeedStep(
    "Waiting for bastion SSH...",
    "bastion SSH",
    "wait for the bastion's SSH",
)
_START_STORAGE = SeedStep(
    "Starting storage container...",
    "start storage container",
    "start the storage container",
)
_WAIT_STORAGE = SeedStep(
    "Waiting for storage SSH...",
    "storage SSH",
    "wait for the storage container's SSH",
)
_READ_LUKS = SeedStep(
    "Reading LUKS metadata...",
    "read LUKS metadata",
    "read LUKS metadata",
)
_START_GIT = SeedStep(
    "Starting git server...",
    "start git server",
    "start a git server in the storage container",
)
_START_FORGEJO = SeedStep(
    "Starting Forgejo...",
    "start Forgejo",
    "start Forgejo in the storage container",
)
_START_S3 = SeedStep(
    "Starting S3 server...",
    "start S3 server",
    "start an S3 server in the storage container",
)
_START_DATABASE = SeedStep(
    "Starting PostgreSQL...",
    "start PostgreSQL",
    "start PostgreSQL in the storage container",
)
_CREATE_RESTIC_REPOSITORY = SeedStep(
    "Creating restic repository...",
    "create restic repository",
    "create a restic repository in the storage container",
)
_CREATE_BORG_REPOSITORY = SeedStep(
    "Creating Borg repository...",
    "create Borg repository",
    "create a Borg repository in the storage container",
)
_CREATE_DRIVES = SeedStep(
    "Creating drives...",
    "create drives",
    "create drives on disk images",
)
_MIX_UP_DRIVES = SeedStep(
    "Mixing up the drives...",
    "unplug a drive, and plug the wrong one in",
    "unplug a drive, and plug the wrong one in",
)
_MOUNT = SeedStep(
    "Mounting volumes...",
    "mount volumes",
    "mount the volumes that nbkp mounts",
)
_UMOUNT = SeedStep(
    "Unmounting volumes...",
    "umount volumes",
    "umount the volumes that nbkp mounts",
)
_SEED_VOLUMES = SeedStep(
    "Seeding volumes...",
    "seed volumes",
    "create sentinels and seed test data",
)


ALL_PARTS = frozenset(GraphPart)
_PARTS_WITH_A_PASSWORD = frozenset(
    {GraphPart.DATABASE, GraphPart.RESTIC, GraphPart.BORG},
)


def seed_steps(
    *,
    docker: bool,
    luks: bool,
    parts: Collection[GraphPart] = ALL_PARTS,
    privileged: bool = True,
    start_containers: bool = True,
) -> list[SeedStep]:
    """Return the steps :func:`seed_demo` reports through its callbacks, in order."""
    drives = GraphPart.DRIVES in parts
    encrypted = luks and privileged
    mounts = encrypted or (drives and privileged)
    docker_steps = [
        *([_BUILD_IMAGE, _CREATE_NETWORK, _START_BASTION] if start_containers else []),
        _WAIT_BASTION,
        *([_START_STORAGE] if start_containers else []),
        _WAIT_STORAGE,
        *([_READ_LUKS] if encrypted else []),
        *(step for part, step, _ in _SERVICES if part in parts),
        *([_CREATE_RESTIC_REPOSITORY] if GraphPart.RESTIC in parts else []),
        *([_CREATE_BORG_REPOSITORY] if GraphPart.BORG in parts else []),
        *([_CREATE_DRIVES] if drives and privileged else []),
        *([_MOUNT] if mounts else []),
        _SEED_VOLUMES,
        *([_UMOUNT] if mounts else []),
        *([_MIX_UP_DRIVES] if drives else []),
    ]
    return docker_steps if docker else [_SEED_VOLUMES]


_SERVICES: tuple[tuple[GraphPart, SeedStep, Callable[[SshEndpoint], None]], ...] = (
    (GraphPart.GIT, _START_GIT, start_git_server),
    (GraphPart.FORGE, _START_FORGEJO, start_forgejo),
    (GraphPart.S3, _START_S3, start_s3_server),
    (GraphPart.DATABASE, _START_DATABASE, start_database_server),
)


@dataclass(frozen=True)
class _Steps:
    on_start: Callable[[str], None] | None
    on_end: Callable[[str, Severity, str | None], None] | None

    def start(self, step: SeedStep) -> None:
        if self.on_start is not None:
            self.on_start(step.running)

    def end(self, step: SeedStep, *, success: bool, detail: str | None = None) -> None:
        if self.on_end is not None:
            self.on_end(step.done, Severity.OK if success else Severity.ERROR, detail)

    @contextmanager
    def run(self, step: SeedStep) -> Generator[None]:
        """Report *step* around the block, as failed if the block raises."""
        self.start(step)
        try:
            yield
        except SeedError as e:
            self.end(step, success=False, detail=e.detail or None)
            raise
        except Exception as e:
            self.end(step, success=False, detail=str(e))
            raise
        self.end(step, success=True)


@dataclass(frozen=True)
class _Containers:
    private_key: Path
    bastion: SshEndpoint
    storage: SshEndpoint
    forge_url: str


def _check_docker(
    base_dir: Path | None,
    *,
    has_docker: bool,
    start_containers: bool,
) -> None:
    """Fail before anything is created when the demo cannot use Docker."""
    if not has_docker:
        raise SeedError(SeedErrorKind.DOCKER_EXTRA_MISSING)
    if not start_containers:
        return
    _require_fresh_seed_dir(base_dir)
    try:
        check_docker()
    except DockerError as e:
        raise SeedError(SeedErrorKind.DOCKER_UNAVAILABLE, e.detail) from e
    if not DOCKER_DIR.is_dir():
        raise SeedError(SeedErrorKind.DOCKER_DIR_MISSING, str(DOCKER_DIR))


def _require_fresh_seed_dir(base_dir: Path | None) -> None:
    """
    Fail before anything is created when *base_dir* holds an earlier seed's key.

    The demo key is written exclusively, never over an existing one, since it logs
    into a privileged container: an earlier Docker seed's ``ssh/`` would make the
    seed fail halfway, after it had looked like the containers were starting.
    """
    ssh_dir = base_dir / SEED_SSH_DIR if base_dir is not None else None
    if ssh_dir is not None and ssh_dir.exists():
        raise SeedError(SeedErrorKind.SEED_DIR_REUSED, str(ssh_dir))


def _seed_dir(base_dir: Path | None) -> Path:
    if base_dir is not None:
        base_dir.mkdir(parents=True, exist_ok=True)
        return base_dir
    else:
        return Path(tempfile.mkdtemp(prefix="nbkp-demo-"))


def seed_plan(
    base_dir: Path | None,
    *,
    docker: bool = True,
    luks: bool = True,
    parts: Collection[GraphPart] = ALL_PARTS,
    privileged: bool = True,
    start_containers: bool = True,
) -> list[str]:
    """
    Return the steps :func:`seed_demo` would perform, for ``--dry-run``.

    Those of :func:`seed_steps`, between creating the seed directory and
    writing the config.
    """
    target = str(base_dir) if base_dir is not None else "a new temp dir (nbkp-demo-*)"
    return [
        f"create seed directory {target}",
        *(
            step.planned
            for step in seed_steps(
                docker=docker,
                luks=luks,
                parts=parts,
                privileged=privileged,
                start_containers=start_containers,
            )
        ),
        "write disks.yaml and syncs.yaml",
    ]


def seed_demo(
    base_dir: Path | None,
    *,
    docker: bool = True,
    luks: bool = True,
    parts: Collection[GraphPart] = ALL_PARTS,
    privileged: bool = True,
    ssh_key: Path | None = None,
    big_file_size: int = 1,
    bandwidth_limit: int = 250,
    credential_provider: CredentialProvider = CredentialProvider.KEYRING,
    on_step_start: Callable[[str], None] | None = None,
    on_step_end: Callable[[str, Severity, str | None], None] | None = None,
    has_docker: bool = _HAS_DOCKER,
    platform: str = sys.platform,
) -> SeedResult:
    """
    Seed *base_dir*, or a new temp dir when it is ``None``.

    *on_step_start* and *on_step_end* receive each step of :func:`seed_steps`:
    its in-progress label (e.g. ``"Building Docker image..."``), then its
    result line. *has_docker* says whether the 'docker' extra is installed.

    Without *docker*, *luks* and *parts* change nothing: both need the containers.

    Without *privileged*, the storage container has no special rights. It can mount
    nothing, so *luks* changes nothing either, hard links take every snapshot, and
    folders stand for the drives.

    With *ssh_key*, the containers run already, as those of ``demo/compose.yaml`` do:
    ``bastion`` and ``backup-server`` accept the key, and Forgejo answers on the
    loopback interface.

    The first source gets in-place snapshots where the filesystem of *base_dir* can
    clone files. *platform* (``sys.platform``) decides how its type is read.

    Every failure is a :class:`SeedError`; the containers it may have
    started are left running (:attr:`SeedError.may_leave_containers`).
    """
    steps = _Steps(on_step_start, on_step_end)
    rsync_opts = (
        RsyncOptions(extra_options=[f"--bwlimit={bandwidth_limit}"])
        if bandwidth_limit
        else RsyncOptions()
    )
    if docker:
        _check_docker(
            base_dir,
            has_docker=has_docker,
            start_containers=ssh_key is None,
        )
    with as_seed_errors():
        return _seed(
            _seed_dir(base_dir),
            docker=docker,
            luks=luks and privileged,
            parts=parts,
            privileged=privileged,
            ssh_key=ssh_key,
            big_file_size=big_file_size,
            rsync_opts=rsync_opts,
            credential_provider=credential_provider,
            steps=steps,
            platform=platform,
        )


@contextmanager
def as_seed_errors() -> Generator[None]:
    """
    Raise what a seeding step fails with as a :class:`SeedError` of its kind.

    Covers every failure the steps report: Docker, SSH (a dropped connection, a
    refused key), the user's SSH config, a command in a container, the files.
    """
    try:
        yield
    except DockerError as e:
        kind = (
            SeedErrorKind.STORAGE_SETUP_FAILED
            if e.kind is DockerErrorKind.PROVISIONING_FAILED
            else SeedErrorKind.DOCKER_FAILED
        )
        raise SeedError(kind, e.detail) from e
    except TimeoutError as e:
        raise SeedError(SeedErrorKind.SSH_NOT_READY, str(e)) from e
    except subprocess.CalledProcessError as e:
        raise SeedError(
            SeedErrorKind.REMOTE_COMMAND_FAILED,
            _called_process_detail(e),
        ) from e
    except SshConfigError as e:
        raise SeedError(SeedErrorKind.SSH_CONFIG_INVALID, str(e)) from e
    # After TimeoutError, which is an OSError too.
    except OSError as e:
        raise SeedError(SeedErrorKind.FILE_OPERATION_FAILED, str(e)) from e
    # Past OSError, what is left of these is the SSH failures that are not
    # OSErrors: a protocol error, a refused key, a connection lost mid-command.
    except ssh_connection_errors() as e:
        raise SeedError(SeedErrorKind.SSH_FAILED, describe_error(e)) from e


def _called_process_detail(e: subprocess.CalledProcessError) -> str:
    stderr = (e.stderr or "").strip()
    return f"{e.cmd!r} exited {e.returncode}" + (f": {stderr}" if stderr else "")


def _seed(
    base_dir: Path,
    *,
    docker: bool,
    luks: bool,
    parts: Collection[GraphPart],
    privileged: bool,
    ssh_key: Path | None,
    big_file_size: int,
    rsync_opts: RsyncOptions,
    credential_provider: CredentialProvider,
    steps: _Steps,
    platform: str,
) -> SeedResult:
    containers = (
        _provide_containers(
            base_dir,
            ssh_key,
            luks=luks,
            privileged=privileged,
            steps=steps,
        )
        if docker
        else None
    )
    snapshot_source = supports_reflinks(base_dir, platform=platform)
    provider = (
        credential_provider
        if luks or not _PARTS_WITH_A_PASSWORD.isdisjoint(parts)
        else CredentialProvider.KEYRING
    )
    chain = (
        docker_demo_config(
            base_dir,
            bastion=containers.bastion,
            private_key=containers.private_key,
            luks_uuid=_read_luks_uuid(containers, steps) if luks else None,
            rsync_options=rsync_opts,
            credential_provider=provider,
            snapshot_source=snapshot_source,
            privileged=privileged,
        )
        if containers is not None
        else build_local_chain_config(
            base_dir,
            rsync_options=rsync_opts,
            retention_rules=RETENTION_RULES,
            snapshot_source=snapshot_source,
        )
    )
    file_config = (
        _extend(
            chain,
            containers,
            parts,
            rsync_opts,
            steps,
            privileged=privileged,
        )
        if containers is not None
        else chain
    )
    with _mounted(without_wrong_drive(file_config), steps) as config:
        _seed_data(config, containers, big_file_size, steps)
    if containers is not None and GraphPart.DRIVES in parts:
        _mix_up_drives(containers.storage, steps, privileged=privileged)
    config_dir = write_config(base_dir, file_config)
    return SeedResult(
        base_dir=base_dir,
        config_dir=config_dir,
        script_config_dir=(
            config_dir
            if file_config == chain
            else write_config(base_dir / "rsync-only", chain)
        ),
        config=file_config,
        bastion_port=containers.bastion.port if containers and not ssh_key else None,
        storage_port=containers.storage.port if containers and not ssh_key else None,
    )


def _mounted(
    file_config: Config,
    steps: _Steps,
) -> AbstractContextManager[Config]:
    """Mount what nbkp mounts, if anything, and yield the config to seed."""
    config = file_config.with_in_place_snapshots()
    if all(volume.mount is None for volume in config.volumes.values()):
        return nullcontext(config)
    return volumes_mounted(
        config,
        resolve_all_endpoints(config),
        on_step_start=steps.on_start,
        on_step_end=steps.on_end,
    )


def _extend(
    chain: Config,
    containers: _Containers,
    parts: Collection[GraphPart],
    rsync_options: RsyncOptions,
    steps: _Steps,
    *,
    privileged: bool,
) -> Config:
    """Return *chain* with *parts*, once what they need on the storage host is there."""
    storage = containers.storage
    _start_services(storage, parts, steps)
    _create_repositories(storage, parts, steps, privileged=privileged)
    return extend_chain_config(
        chain,
        parts,
        drives=(
            _create_drives(storage, steps)
            if GraphPart.DRIVES in parts and privileged
            else None
        ),
        forge_url=containers.forge_url,
        rsync_options=rsync_options,
        retention_rules=RETENTION_RULES,
        privileged=privileged,
    )


def _start_services(
    storage: SshEndpoint,
    parts: Collection[GraphPart],
    steps: _Steps,
) -> None:
    for part, step, start in _SERVICES:
        if part in parts:
            with steps.run(step):
                start(storage)


def _create_repositories(
    storage: SshEndpoint,
    parts: Collection[GraphPart],
    steps: _Steps,
    *,
    privileged: bool,
) -> None:
    """Create those of restic and Borg that *parts* has."""
    for part, step, create, path in (
        (
            GraphPart.RESTIC,
            _CREATE_RESTIC_REPOSITORY,
            create_restic_repository,
            restic_repository,
        ),
        (
            GraphPart.BORG,
            _CREATE_BORG_REPOSITORY,
            create_borg_repository,
            borg_repository,
        ),
    ):
        if part in parts:
            with steps.run(step):
                create(storage, path(privileged=privileged))


def _create_drives(storage: SshEndpoint, steps: _Steps) -> DriveUuids:
    with steps.run(_CREATE_DRIVES):
        return create_drives(storage)


def _mix_up_drives(storage: SshEndpoint, steps: _Steps, *, privileged: bool) -> None:
    with steps.run(_MIX_UP_DRIVES):
        if privileged:
            _require_mounted([mix_up_drives(storage)])
        else:
            mix_up_drive_folders(storage)


def supports_reflinks(
    directory: Path,
    *,
    platform: str,
    run: VolumeCommandRunner = run_on_volume,
) -> bool:
    """Return whether files in *directory* are known to be cloneable."""
    volume = LocalVolume(slug="demo", path=str(directory))
    fs_type = probe_filesystem_type(volume, {}, platform=platform, run=run)
    return probe_reflink_support(volume, fs_type, {}, run=run) is True


def _provide_containers(
    base_dir: Path,
    ssh_key: Path | None,
    *,
    luks: bool,
    privileged: bool,
    steps: _Steps,
) -> _Containers:
    """Start the containers, or with *ssh_key*, find those that run already."""
    if ssh_key is None:
        return _start_containers(
            base_dir,
            luks=luks,
            privileged=privileged,
            steps=steps,
        )
    bastion, storage = (
        create_test_ssh_endpoint(slug, host, 22, ssh_key)
        for slug, host in (("bastion", "bastion"), ("storage", "backup-server"))
    )
    with steps.run(_WAIT_BASTION):
        wait_for_ssh(bastion)
    with steps.run(_WAIT_STORAGE):
        wait_for_ssh(storage)
    return _Containers(ssh_key, bastion, storage, f"http://127.0.0.1:{FORGEJO_PORT}")


def _start_containers(
    base_dir: Path,
    *,
    luks: bool,
    privileged: bool,
    steps: _Steps,
) -> _Containers:
    private_key, public_key = generate_ssh_keypair(base_dir)
    authorized_key = public_key.read_text().strip()

    with steps.run(_BUILD_IMAGE):
        build_docker_image()

    with steps.run(_CREATE_NETWORK):
        network_name = create_docker_network()

    with steps.run(_START_BASTION):
        bastion_port = start_bastion_container(
            BASTION_CONTAINER_NAME,
            network_name,
            authorized_key,
        )
    bastion = create_test_ssh_endpoint(
        "bastion",
        "127.0.0.1",
        bastion_port,
        private_key,
    )
    with steps.run(_WAIT_BASTION):
        wait_for_ssh(bastion)

    with steps.run(_START_STORAGE):
        storage_port = (
            start_storage_container(
                STORAGE_CONTAINER_NAME,
                network_name,
                authorized_key,
                demo_polkit_rules(),
                drives=luks,
            )
            if privileged
            else start_unprivileged_storage_container(
                STORAGE_CONTAINER_NAME,
                network_name,
                authorized_key,
            )
        )
    storage = create_test_ssh_endpoint(
        "storage",
        "127.0.0.1",
        storage_port,
        private_key,
    )
    with steps.run(_WAIT_STORAGE):
        wait_for_ssh(storage)
    return _Containers(private_key, bastion, storage, forgejo_url(storage))


def demo_polkit_rules() -> str:
    """Return the polkit rules that let nbkp mount on the storage host."""
    return generate_polkit_rules(
        {"testuser": [UdisksFeature.FIXED_PATH, UdisksFeature.ENCRYPTION]},
    )


def _read_luks_uuid(containers: _Containers, steps: _Steps) -> str:
    with steps.run(_READ_LUKS):
        meta = read_luks_metadata(containers.storage)
        if not meta.available or meta.uuid is None:
            raise SeedError(
                SeedErrorKind.STORAGE_SETUP_FAILED,
                "it has no encrypted volume",
            )
    return meta.uuid


def docker_demo_config(
    base_dir: Path,
    *,
    bastion: SshEndpoint,
    private_key: Path,
    luks_uuid: str | None,
    rsync_options: RsyncOptions,
    credential_provider: CredentialProvider,
    snapshot_source: bool,
    privileged: bool = True,
) -> Config:
    """
    Chain layout matching the integration test, through *bastion*.

    The storage container is reached as ``backup-server`` behind the bastion,
    with *private_key*. Without *luks_uuid* there is no encrypted volume.
    *snapshot_source* asks for in-place snapshots of the first source. Without
    *privileged* there is no volume on btrfs.
    """
    proxied = create_test_ssh_endpoint(
        "via-bastion",
        "backup-server",
        22,
        private_key,
        proxy_jump="bastion",
    )
    chain = build_chain_config(
        base_dir,
        bastion,
        proxied,
        luks_uuid=luks_uuid,
        rsync_options=rsync_options,
        retention_rules=RETENTION_RULES,
        snapshot_source=snapshot_source,
        credential_provider=credential_provider,
        credential_command=(
            DEMO_CREDENTIAL_COMMAND
            if credential_provider is CredentialProvider.COMMAND
            else None
        ),
    )
    return chain if privileged else without_btrfs(chain)


def mark_cloud_folders(config: Config, resolved: ResolvedEndpoints) -> None:
    """Give an id to the folders of the syncs of *config* on a cloud service."""
    folders = init_folders(
        FolderSetup(
            config,
            resolved,
            scope_of(config),
            Lock(),
            no_credential_fn,
            apply=True,
        ),
    )
    left = next((f for f in folders if f.kind is not FolderInitKind.MARKED), None)
    if left is not None:
        raise SeedError(
            SeedErrorKind.STORAGE_SETUP_FAILED,
            f"{left.folder} has no id: {left.detail or kebab(left.kind)}",
        )


@contextmanager
def volumes_mounted(
    config: Config,
    resolved: ResolvedEndpoints,
    *,
    passphrase_fn: CredentialFn = lambda _: SecretStr(LUKS_PASSPHRASE),
    run: VolumeCommandRunner = run_on_volume,
    on_step_start: Callable[[str], None] | None = None,
    on_step_end: Callable[[str, Severity, str | None], None] | None = None,
) -> Generator[Config]:
    """
    Mount the volumes that nbkp mounts around the block, and check the umount.

    Yields *config* with the path of each.

    The umount + lock also runs when mounting fails, as in
    ``disks/session.py``: the volume may already be unlocked by then.  A
    failed umount leaves the demo LUKS volume unlocked: it is reported and,
    when the block itself succeeded, turned into a ``SeedError``.  The udisks
    steps run through *run*, unlocking with the demo passphrase
    (*passphrase_fn*). The mount and umount steps are reported through
    *on_step_start* and *on_step_end*, as :func:`seed_demo` reports them.
    """
    steps = _Steps(on_step_start, on_step_end)
    try:
        with steps.run(_MOUNT):
            results = mount_phase(
                config,
                resolved,
                passphrase_fn=passphrase_fn,
                run=run,
            )
            _require_mounted(results)
        yield apply_effective_paths(config, build_mount_observations(results))
    finally:
        failed_umount = _umount(config, resolved, steps, run=run)
    if failed_umount is not None:
        raise SeedError(
            SeedErrorKind.UMOUNT_FAILED,
            _failure_message(failed_umount),
            result=failed_umount,
        )


def _require_mounted(results: Sequence[MountResult]) -> None:
    """Raise a ``mount-failed`` error for the first of *results* that failed."""
    failed = next((result for result in results if not result.success), None)
    if failed is not None:
        raise SeedError(
            SeedErrorKind.MOUNT_FAILED,
            _failure_message(failed),
            result=failed,
        )


def _umount(
    config: Config,
    resolved: ResolvedEndpoints,
    steps: _Steps,
    *,
    run: VolumeCommandRunner,
) -> UmountResult | None:
    """Umount + lock; returns the failed result, if any."""
    steps.start(_UMOUNT)
    failed = next(
        (r for r in umount_volumes(config, resolved, run=run) if not r.success),
        None,
    )
    steps.end(
        _UMOUNT,
        success=failed is None,
        detail=_failure_message(failed) if failed is not None else None,
    )
    return failed


def _failure_message(result: MountResult | UmountResult) -> str:
    """
    Return the failed command's own message, or else the failure kind.

    Data for the step line, not the rendered message: the CLI renders that
    from :attr:`SeedError.result`.
    """
    failure_message = result.failure.message if result.failure is not None else None
    return failure_message or str(result.failure_reason or "unknown error")


def _seed_data(
    config: Config,
    containers: _Containers | None,
    big_file_size: int,
    steps: _Steps,
) -> None:
    storage = containers.storage if containers is not None else None

    with steps.run(_SEED_VOLUMES):
        create_seed_sentinels(
            config,
            remote_exec=(
                (lambda _vol, command: ssh_run(storage, command))
                if storage is not None
                else None
            ),
        )
        seed_volume(
            config.volumes[VolumeSlug("src-local-bare")],
            big_file_size_bytes=big_file_size * 1024 * 1024,
        )
        mark_cloud_folders(config, resolve_all_endpoints(config))
