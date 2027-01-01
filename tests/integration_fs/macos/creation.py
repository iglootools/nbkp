"""Creating the volumes of the macOS tests with the script of `disks create-script`."""

import fcntl
import re
import subprocess
import tempfile
from collections.abc import Collection, Generator, Mapping
from contextlib import contextmanager
from pathlib import Path

from nbkp.config import (
    ApfsMountConfig,
    Config,
    CredentialId,
    DiskImageMountConfig,
    LocalVolume,
    NewImageConfig,
    NewVolumeConfig,
    VeraCryptMountConfig,
    VolumeSlug,
)
from nbkp.disks.create_on_mac import mac_creation_script, plan_mac_creation
from nbkp.mountengine.veracrypt.checks import VERACRYPT

type MacMount = ApfsMountConfig | DiskImageMountConfig | VeraCryptMountConfig

PASSPHRASE = "a passphrase, with spaces"

# A prompt can be before the name, on the same line, as nothing here ends it.
_CREATED = re.compile(r"(\S+): created\. .*volume-uuid: (\S+)$", re.MULTILINE)


@contextmanager
def veracrypt_to_itself(*, needed: bool = True) -> Generator[None]:
    """
    Wait until no other test opens a VeraCrypt volume, if it is *needed*.

    VeraCrypt looks for a free slot and a free directory, then takes them. Two that do
    so at once take the same: one fails with "Volume slot unavailable", or macOS cannot
    mount what it was given. The lock is that of the user, for the tests of every
    checkout.
    """
    if not needed:
        yield
        return
    with (Path(tempfile.gettempdir()) / "nbkp-tests-veracrypt.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def config_of[S: str](mounts: Mapping[S, MacMount]) -> Config:
    return Config(
        volumes={
            name: LocalVolume(slug=name, mount=mount) for name, mount in mounts.items()
        },
    )


def creation_script[S: str](
    mounts: Mapping[S, MacMount],
    destroy_data: Collection[str] = (),
) -> str:
    config = config_of(mounts)
    erasable = [VolumeSlug(name) for name in destroy_data]
    plan = plan_mac_creation(config, {}, destroy_data=erasable)
    script = mac_creation_script(config, {}, plan)
    assert script is not None, plan
    return script


def run_creation(
    script: str,
    *answers: str,
    env: dict[str, str] | None = None,
) -> tuple[int, str]:
    """Run *script*, typing *answers*, and return its exit code and what it said."""
    with veracrypt_to_itself(needed=VERACRYPT in script):
        done = subprocess.run(
            ["/bin/sh", "-c", script],
            input="".join(f"{answer}\n" for answer in answers),
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
    return done.returncode, done.stdout + done.stderr


def create[S: str](
    mounts: Mapping[S, MacMount],
    *answers: str,
    destroy_data: Collection[str] = (),
) -> dict[VolumeSlug, str]:
    """Create *mounts*, and return the UUIDs that the script says to add, by name."""
    code, said = run_creation(creation_script(mounts, destroy_data), *answers)
    assert code == 0, said
    return uuids_in(said)


def uuids_in(said: str) -> dict[VolumeSlug, str]:
    return {VolumeSlug(name): uuid for name, uuid in _CREATED.findall(said)}


def new_image(
    image: Path,
    size: str,
    filesystem: str = "apfs",
    *,
    encrypted: bool = False,
) -> DiskImageMountConfig:
    return DiskImageMountConfig(
        image=str(image),
        passphrase_id=CredentialId("outer") if encrypted else None,
        drive=NewImageConfig.model_validate({"size": size, "filesystem": filesystem}),
    )


def new_veracrypt(
    image: Path,
    filesystem: str = "hfs+",
    pim: int = 0,
) -> VeraCryptMountConfig:
    return VeraCryptMountConfig(
        image=str(image),
        passphrase_id=CredentialId("outer"),
        pim=pim or None,
        drive=NewImageConfig.model_validate(
            {"size": "40MiB", "filesystem": filesystem},
        ),
    )


def new_apfs(*, encrypted: bool) -> ApfsMountConfig:
    return ApfsMountConfig(
        passphrase_id=CredentialId("outer") if encrypted else None,
        drive=NewVolumeConfig(),
    )


def typed(passphrase: str = PASSPHRASE) -> tuple[str, str]:
    """Return the passphrase as the script asks for it: twice."""
    return passphrase, passphrase
