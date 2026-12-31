"""
What to set up on a host before nbkp can mount volumes there, one step at a time.

It is all the setup that is the host's own, in two parts that can be done apart:
installing packages, and configuring what they bring. What is particular to a volume,
such as its filesystem, its sentinel or an fstab entry, is not part of it. See "Set up a
host" in docs/usage.md.
"""

from collections.abc import Collection, Sequence
from dataclasses import dataclass, replace
from enum import StrEnum, auto
from typing import Literal

from nbkp.mountengine.udisks.auth import (
    POLKIT_RULES_PATH,
    UdisksFeature,
)
from nbkp.mountengine.udisks.checks import TCRYPT_CONF
from nbkp.mountengine.udisks.hosts import LinuxHost
from nbkp.shelltemplate import render

MOUNT_OPTIONS_CONF = "/etc/udisks2/mount_options.conf"

_BTRFS_OPTION = "user_subvol_rm_allowed"


class Distro(StrEnum):
    """A Linux distribution, which decides how packages are installed."""

    DEBIAN = auto()
    UBUNTU = auto()
    FEDORA = auto()


class SetupPart(StrEnum):
    """A part of the setup that can be done without the other."""

    APPS = auto()
    """Installing packages."""
    CONF = auto()
    """Writing configuration, and restarting what reads it."""


ALL_PARTS = frozenset(SetupPart)

# What preparing a drive takes. Their names are the same with apt and dnf.
DRIVE_TOOLS = ("cryptsetup", "gdisk", "btrfs-progs", "xfsprogs", "exfatprogs")
# What makes working on the host easier. nbkp uses none of them.
CONSOLE_HELPERS = ("tmux", "htop", "ncdu")


@dataclass(frozen=True)
class BackupTools:
    """The packages that the syncs on a host need, besides those that mount."""

    apt: tuple[str, ...] = ()
    dnf: tuple[str, ...] = ()
    unpackaged: tuple[str, ...] = ()
    """The programs that nbkp knows no package for. The script does not name them, as it
    can be uploaded, and they can be the user's own."""

    def with_packages(self, names: Sequence[str]) -> BackupTools:
        """Return these and the packages *names*, which apt and dnf both have."""
        return replace(
            self,
            apt=tuple(dict.fromkeys([*self.apt, *names])),
            dnf=tuple(dict.fromkeys([*self.dnf, *names])),
        )


_NO_TOOLS = BackupTools()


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

    function: str
    """The name of its function in the script."""
    title: str
    why: str
    snippets: tuple[Snippet, ...]
    """How to do it by hand. How the script does it is in its template."""


def setup_steps(
    host: LinuxHost,
    distro: Distro | None = None,
    *,
    parts: Collection[SetupPart] = ALL_PARTS,
    tools: BackupTools = _NO_TOOLS,
) -> list[SetupStep]:
    """
    Return the steps of *parts* that prepare *host* for its volumes and its syncs.

    Without a *distro*, they are for all of them, and the script finds out on the host.
    There are none when the host needs nothing of *parts*.
    """
    return [
        *(
            [_install_packages(host, distro, tools)]
            if SetupPart.APPS in parts and (host.uses_udisks or tools.apt)
            else []
        ),
        *(
            _configuration_steps(host)
            if SetupPart.CONF in parts and host.uses_udisks
            else []
        ),
    ]


def _configuration_steps(host: LinuxHost) -> list[SetupStep]:
    return [
        _install_polkit_rule(host),
        *([_ALLOW_VERACRYPT] if host.uses_veracrypt else []),
        *([_ALLOW_SNAPSHOT_DELETION] if host.discovers_btrfs else []),
        _RESTART_UDISKS,
    ]


def generate_setup_script(
    host: LinuxHost,
    distro: Distro | None = None,
    *,
    parts: Collection[SetupPart] = ALL_PARTS,
    tools: BackupTools = _NO_TOOLS,
) -> str:
    """
    Return a shell script that runs the :func:`setup_steps`, a function for each.

    It names neither the host nor its volumes, as it can be uploaded. Running it again
    changes nothing more.
    """
    return render(
        "nbkp.mountengine.udisks",
        "setup-host.sh.j2",
        steps=setup_steps(host, distro, parts=parts, tools=tools),
        distro=distro,
        packages=_packages(host, tools),
        uses_udisks=host.uses_udisks,
        polkit_rules=_polkit_rules(host),
        tcrypt_conf=TCRYPT_CONF,
        mount_options=_MOUNT_OPTIONS,
        btrfs_option=_BTRFS_OPTION,
        done=(
            "This host is ready for nbkp."
            if set(parts) >= ALL_PARTS
            else "This part of the setup is done."
        ),
    )


@dataclass(frozen=True)
class _Packages:
    """What to install, as the arguments of each package manager."""

    apt: str
    dnf: str


def _packages(host: LinuxHost, tools: BackupTools) -> _Packages:
    uses_lvm = bool(host.volumes[UdisksFeature.LVM])
    uses_python = bool(host.volumes[UdisksFeature.INNER_PARTITION])

    def names(polkit: str, others: tuple[str, ...]) -> str:
        return " ".join(
            [
                *(["udisks2", polkit] if host.uses_udisks else []),
                *(["udisks2-btrfs"] if host.uses_btrfs else []),
                *(["udisks2-lvm2"] if uses_lvm else []),
                *(["python3"] if uses_python else []),
                *others,
            ],
        )

    return _Packages(apt=names("polkitd", tools.apt), dnf=names("polkit", tools.dnf))


def _install_packages(
    host: LinuxHost,
    distro: Distro | None,
    tools: BackupTools,
) -> SetupStep:
    packages = _packages(host, tools)
    apt, dnf = f"sudo apt install {packages.apt}", f"sudo dnf install {packages.dnf}"
    match distro:
        case Distro.DEBIAN | Distro.UBUNTU:
            snippets = (Snippet(apt),)
        case Distro.FEDORA:
            snippets = (Snippet(dnf),)
        case None:
            snippets = (
                Snippet(apt, note="On Debian and Ubuntu:"),
                Snippet(dnf, note="On Fedora:"),
            )
    return SetupStep(
        function="install_packages",
        title=(
            "Install what the volumes and the syncs need"
            if host.uses_udisks
            else "Install what nbkp runs"
        ),
        why=(
            "udisks mounts the volumes, and polkit decides who may ask it to."
            if host.uses_udisks
            else "nbkp mounts no drive there, so it needs no permission."
        ),
        snippets=snippets,
    )


def _polkit_rules(host: LinuxHost) -> Snippet:
    content = "\n".join(host.polkit_block().content.splitlines())
    return Snippet(content, "javascript", POLKIT_RULES_PATH)


def _install_polkit_rule(host: LinuxHost) -> SetupStep:
    return SetupStep(
        function="install_polkit_rule",
        title="Let the backup user mount the volumes without a password",
        why="nbkp runs with nobody there to type one.",
        snippets=(_polkit_rules(host),),
    )


_ALLOW_VERACRYPT = SetupStep(
    function="allow_veracrypt",
    title="Let udisks unlock VeraCrypt volumes",
    why="It leaves them alone unless this file exists. The file can be empty.",
    snippets=(Snippet(f"sudo touch {TCRYPT_CONF}"),),
)

_MOUNT_OPTIONS = Snippet(
    f"[defaults]\nbtrfs_allow={_BTRFS_OPTION}\nbtrfs_defaults={_BTRFS_OPTION}",
    "ini",
    MOUNT_OPTIONS_CONF,
)

_ALLOW_SNAPSHOT_DELETION = SetupStep(
    function="allow_snapshot_deletion",
    title="Let the backup user delete btrfs snapshots",
    why="Pruning old ones needs this mount option, for all btrfs volumes.",
    snippets=(_MOUNT_OPTIONS,),
)

_RESTART_UDISKS = SetupStep(
    function="restart_udisks",
    title="Start udisks, now and with the host",
    why="It reads its configuration when it starts. What is mounted stays so.",
    snippets=(
        Snippet(
            "sudo systemctl enable udisks2.service\n"
            "sudo systemctl restart udisks2.service",
        ),
    ),
)
