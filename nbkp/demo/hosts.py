"""
What the parts of the demo's graph need on the storage host: servers and drives.

The servers run as the user, and answer on the loopback interface alone, but for the
web port of Forgejo: the container publishes it, for nbkp to list the repositories.
"""

import json
import subprocess
from collections.abc import Collection
from pathlib import Path

from pydantic import SecretStr

from nbkp.config import (
    Config,
    CredentialId,
    RemoteVolume,
    SshEndpoint,
    UdisksMountConfig,
    VolumeSlug,
)
from nbkp.demo.graph import (
    DATABASE,
    DATABASE_USER,
    DRIVE_MISSING,
    DRIVE_PLUGGED_IN,
    DRIVE_WRONG,
    FORGEJO_SSH_PORT,
    FORGEJO_USER,
    RCLONE_CONFIG,
    REPOSITORIES,
    RESTIC_REPOSITORY,
    S3_BUCKET,
    S3_PORT,
    S3_REMOTE,
    WRONG_DRIVE_LABEL,
    DriveUuids,
)
from nbkp.disks import MountResult, mount_phase
from nbkp.remote.fabricssh import run_remote_command
from nbkp.remote.resolution import resolve_all_endpoints
from nbkp.remote.testkit.constants import (
    DATABASE_PASSWORD,
    FORGEJO_PASSWORD,
    FORGEJO_PORT,
    RESTIC_PASSWORD,
    S3_SECRET_KEY,
)
lazy from nbkp.remote.testkit.throwaway import attach_disk, detach_disk, format_disk

_SCRIPTS_DIR = Path(__file__).resolve().parent / "services"


def start_git_server(host: SshEndpoint) -> None:
    """Serve :data:`~nbkp.demo.graph.REPOSITORIES` on *host*, by their addresses."""
    _start(host, "git.sh", REPOSITORIES)


def start_forgejo(host: SshEndpoint) -> None:
    """Serve :data:`~nbkp.demo.graph.REPOSITORIES` from a forge on *host*."""
    _start(
        host,
        "forgejo.sh",
        [str(FORGEJO_PORT), str(FORGEJO_SSH_PORT), FORGEJO_USER, *REPOSITORIES],
        secret=FORGEJO_PASSWORD,
    )


def start_s3_server(host: SshEndpoint) -> None:
    """Serve an empty S3 bucket on *host*, and configure rclone for it there."""
    _start(
        host,
        "s3.sh",
        [str(S3_PORT), S3_BUCKET, S3_REMOTE, RCLONE_CONFIG],
        secret=S3_SECRET_KEY,
    )


def start_database_server(host: SshEndpoint) -> None:
    """Start PostgreSQL on *host*, with a small database."""
    _start(
        host,
        "database.sh",
        [DATABASE_USER, DATABASE],
        secret=DATABASE_PASSWORD,
    )


def create_restic_repository(host: SshEndpoint) -> str:
    """
    Create an empty restic repository on *host*, which nbkp never does.

    Returns its id, which the config has to name.
    """
    created = _start(host, "restic.sh", [RESTIC_REPOSITORY], secret=RESTIC_PASSWORD)
    return str(json.loads(created)["id"])


def create_drives(host: SshEndpoint) -> DriveUuids:
    """
    Plug two new drives in to *host*.

    Both are there until :func:`mix_up_drives`, for their sentinels to be created.
    """
    plugged_in, missing = (
        _create_drive(host, slug, label)
        for slug, label in (
            (DRIVE_PLUGGED_IN, "offsite-1"),
            (DRIVE_MISSING, "offsite-2"),
        )
    )
    return DriveUuids(plugged_in=plugged_in, missing=missing)


def mix_up_drives(host: SshEndpoint) -> MountResult:
    """
    Pull one drive out, and plug in another in the place of a third.

    The other one has the label of the drive that the config expects, and so its path,
    but none of its sentinels. Returns how mounting it went.
    """
    detach_disk(host, DRIVE_MISSING)
    uuid = _create_drive(host, DRIVE_WRONG, WRONG_DRIVE_LABEL)
    # As a desktop does by itself when somebody plugs a drive in.
    config = Config(
        ssh_endpoints={host.slug: host},
        volumes={
            DRIVE_WRONG: RemoteVolume(
                slug=DRIVE_WRONG,
                ssh_endpoint=host.slug,
                mount=UdisksMountConfig(device_uuid=uuid),
            ),
        },
    )
    [result] = mount_phase(
        config,
        resolve_all_endpoints(config),
        passphrase_fn=_no_passphrase,
    )
    return result


def plug_in_missing_drive(host: SshEndpoint) -> None:
    """Plug the drive that :func:`mix_up_drives` pulled out back in."""
    attach_disk(host, DRIVE_MISSING)


def _no_passphrase(credential_id: CredentialId) -> SecretStr:
    raise LookupError(credential_id)


def _create_drive(host: SshEndpoint, name: VolumeSlug, label: str) -> str:
    attach_disk(host, name)
    return format_disk(host, name, label)


def _start(
    host: SshEndpoint,
    script: str,
    args: Collection[str],
    *,
    secret: str = "",
) -> str:
    """
    Run one of the scripts in ``services/`` on *host*, giving it *secret* to read.

    Returns what the script printed. Raises :class:`subprocess.CalledProcessError` with
    it when the script fails.
    """
    text = (_SCRIPTS_DIR / script).read_text(encoding="utf-8")
    result = run_remote_command(
        host,
        ["bash", "-c", text, script, *args],
        stdin=f"{secret}\n",
    )
    if result.returncode != 0:
        raise subprocess.CalledProcessError(
            result.returncode,
            [script, *args],
            result.stdout,
            result.stderr,
        )
    return result.stdout
