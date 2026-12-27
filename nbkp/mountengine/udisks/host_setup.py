"""
What to set up on a host before nbkp can mount volumes there, one step at a time.

It is all the setup that is the host's own. What is particular to a volume, such as
its filesystem, its sentinel or an fstab entry, is not part of it. See "Set up a host"
in docs/usage.md.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum, auto
from textwrap import dedent
from typing import Literal

from nbkp.mountengine.udisks.auth import (
    POLKIT_RULES_PATH,
    UdisksFeature,
    generate_polkit_rules,
)
from nbkp.mountengine.udisks.checks import TCRYPT_CONF
from nbkp.mountengine.udisks.hosts import UdisksHost

MOUNT_OPTIONS_CONF = "/etc/udisks2/mount_options.conf"

_BTRFS_OPTION = "user_subvol_rm_allowed"
_MOUNT_OPTIONS = dedent(f"""\
    [defaults]
    btrfs_allow={_BTRFS_OPTION}
    btrfs_defaults={_BTRFS_OPTION}
    """)


class Distro(StrEnum):
    """A Linux distribution, which decides how packages are installed."""

    DEBIAN = auto()
    UBUNTU = auto()
    FEDORA = auto()


@dataclass(frozen=True)
class Snippet:
    """Something to run on the host, or to write to a file there."""

    code: str
    language: Literal["bash", "javascript", "ini"] = "bash"
    path: str | None = None
    """The file it is the content of, ``None`` for a command."""
    note: str | None = None
    """When it applies, if not always."""


@dataclass(frozen=True)
class SetupStep:
    """One thing to set up on a host."""

    title: str
    why: str
    snippets: tuple[Snippet, ...]


def setup_steps(host: UdisksHost, distro: Distro | None = None) -> list[SetupStep]:
    """
    Return the steps that prepare *host* for the volumes it has.

    Without a *distro*, they are for all of them.
    """
    return [
        _install_packages(host, distro),
        _install_polkit_rule(host),
        *([_ALLOW_VERACRYPT] if host.uses_veracrypt else []),
        *([_ALLOW_SNAPSHOT_DELETION] if host.discovers_btrfs else []),
        _RESTART_UDISKS,
    ]


def _install_packages(host: UdisksHost, distro: Distro | None) -> SetupStep:
    uses_lvm = bool(host.volumes[UdisksFeature.LVM])

    def names(polkit: str) -> str:
        return " ".join(
            [
                "udisks2",
                polkit,
                *(["udisks2-btrfs"] if host.uses_btrfs else []),
                *(["udisks2-lvm2"] if uses_lvm else []),
            ],
        )

    apt, dnf = names("polkitd"), names("polkit")
    match distro:
        case Distro.DEBIAN | Distro.UBUNTU:
            snippets = (Snippet(f"sudo apt install {apt}"),)
        case Distro.FEDORA:
            snippets = (Snippet(f"sudo dnf install {dnf}"),)
        case None:
            snippets = (
                Snippet(f"sudo apt install {apt}", note="On Debian and Ubuntu:"),
                Snippet(f"sudo dnf install {dnf}", note="On Fedora:"),
            )
    return SetupStep(
        title="Install what mounts the volumes",
        why="udisks mounts them, and polkit decides who may ask it to.",
        snippets=snippets,
    )


def _install_polkit_rule(host: UdisksHost) -> SetupStep:
    rules: Sequence[str] = generate_polkit_rules(host.grants).splitlines()
    content = "\n".join(rules)
    return SetupStep(
        title="Let the backup user mount the volumes without a password",
        why="nbkp runs with nobody there to type one.",
        snippets=(Snippet(content, "javascript", POLKIT_RULES_PATH),),
    )


_ALLOW_VERACRYPT = SetupStep(
    title="Let udisks unlock VeraCrypt volumes",
    why="It leaves them alone unless this file exists. The file can be empty.",
    snippets=(Snippet(f"sudo touch {TCRYPT_CONF}"),),
)

_ALLOW_SNAPSHOT_DELETION = SetupStep(
    title="Let the backup user delete btrfs snapshots",
    why="Pruning old ones needs this mount option, for all btrfs volumes.",
    snippets=(Snippet(_MOUNT_OPTIONS.rstrip("\n"), "ini", MOUNT_OPTIONS_CONF),),
)

_RESTART_UDISKS = SetupStep(
    title="Start udisks, now and with the host",
    why="It reads its configuration when it starts. What is mounted stays so.",
    snippets=(
        Snippet(
            "sudo systemctl enable udisks2.service\n"
            "sudo systemctl restart udisks2.service",
        ),
    ),
)
