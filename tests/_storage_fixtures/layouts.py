"""Creates drives on the storage host with the script of ``disks create-script``."""

from collections.abc import Generator, Mapping
from contextlib import contextmanager
from typing import Any

from nbkp.config import (
    Config,
    LuksEncryptionConfig,
    RemoteVolume,
    SshEndpoint,
    UdisksMountConfig,
    VeraCryptEncryptionConfig,
)
from nbkp.disks.create import creation_scripts, plan_creation
from nbkp.remote.resolution import resolve_all_endpoints
from nbkp.remote.testkit.docker import ssh_run
from nbkp.remote.testkit.throwaway import make_image, run_as_root, throwaway_disk

LUKS = LuksEncryptionConfig(passphrase_id="new", weak_key_derivation=True)
VERACRYPT = VeraCryptEncryptionConfig(passphrase_id="new", pim=1)
# As long as VeraCrypt wants it with a low PIM, which makes it fast.
PASSPHRASE = "twenty characters or more"

# The settings in `mount` of each volume.
type Mounts = Mapping[str, dict[str, Any]]


def config_of(endpoint: SshEndpoint, disk: str, mounts: Mounts) -> Config:
    """Return a config that has *mounts* on *disk*."""
    return Config(
        ssh_endpoints={endpoint.slug: endpoint},
        volumes={
            slug: RemoteVolume(
                slug=slug,
                ssh_endpoint=endpoint.slug,
                mount=UdisksMountConfig.model_validate(
                    {**mount, "drive": {**mount["drive"], "disk": disk}},
                ),
            )
            for slug, mount in mounts.items()
        },
    )


def creation_script(config: Config) -> str:
    """Return the script that creates the only disk of *config*."""
    resolved = resolve_all_endpoints(config)
    plan = plan_creation(config, resolved)
    [script] = creation_scripts(config, resolved, plan, "nobody").values()
    return script


def run_creation(
    endpoint: SshEndpoint,
    script: str,
    mounts: Mounts,
) -> tuple[int, str]:
    """Run *script*, typing the names of the volumes in the order that it asks."""
    names = sorted(mounts, key=lambda slug: "size" not in mounts[slug]["drive"])
    # One passphrase for each encrypted partition, typed twice.
    typed = f"{' '.join(names)}\n{PASSPHRASE}\n{PASSPHRASE}\n"
    done = run_as_root(endpoint, script, typed)
    return done.returncode, done.stdout + done.stderr


@contextmanager
def created_disk(
    endpoint: SshEndpoint,
    name: str,
    mounts: Mounts,
    sector_size: int = 512,
) -> Generator[str]:
    """Create *mounts* on a new disk, and yield the link to find it by."""
    with throwaway_disk(endpoint, name, sector_size) as disk:
        script = creation_script(config_of(endpoint, disk, mounts))
        code, said = run_creation(endpoint, script, mounts)
        assert code == 0, said
        yield disk


def image_config(endpoint: SshEndpoint, image: str, mounts: Mounts) -> Config:
    """Return a config that has *mounts* in the disk image at *image*."""
    return Config(
        ssh_endpoints={endpoint.slug: endpoint},
        volumes={
            slug: RemoteVolume(
                slug=slug,
                ssh_endpoint=endpoint.slug,
                mount=UdisksMountConfig.model_validate({**mount, "image": image}),
            )
            for slug, mount in mounts.items()
        },
    )


def run_image_creation(endpoint: SshEndpoint, script: str) -> tuple[int, str]:
    """Run *script*, which only asks for passphrases."""
    # More than any image has encrypted partitions. Each is typed twice.
    done = run_as_root(endpoint, script, f"{PASSPHRASE}\n" * 8)
    return done.returncode, done.stdout + done.stderr


def create_image_file(endpoint: SshEndpoint, image: str, mounts: Mounts) -> Config:
    """Create a disk image at *image*, and return a config that has *mounts* in it."""
    config = image_config(endpoint, image, mounts)
    code, said = run_image_creation(endpoint, creation_script(config))
    assert code == 0, said
    return config


def image_path(endpoint: SshEndpoint, name: str) -> str:
    """Return where throwaway-disk.sh has the image of a disk."""
    hostname = ssh_run(endpoint, ["hostname"]).stdout.strip()
    return f"/var/lib/nbkp-throwaway/{hostname}/{name}.img"


@contextmanager
def created_image(endpoint: SshEndpoint, name: str, mounts: Mounts) -> Generator[str]:
    """Create *mounts* on a new disk, and yield the path of the image that it is."""
    with created_disk(endpoint, name, mounts):
        yield make_image(endpoint, name)
