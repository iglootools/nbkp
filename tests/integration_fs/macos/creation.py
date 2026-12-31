"""Creating the volumes of the macOS tests with the script of `disks create-script`."""

import re
import subprocess
from collections.abc import Collection, Mapping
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

type MacMount = ApfsMountConfig | DiskImageMountConfig | VeraCryptMountConfig

PASSPHRASE = "a passphrase, with spaces"

# A prompt can be before the name, on the same line, as nothing here ends it.
_CREATED = re.compile(r"(\S+): created\. .*volume-uuid: (\S+)$", re.MULTILINE)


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
