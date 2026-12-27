"""
Generate the polkit rule for mount management authorization.

udisks is authorized purely by polkit — there is no ``sudo``/sudoers path.
A rule on each host grants the backup user the udisks actions needed to
unlock, mount, unmount, and lock its volumes without an interactive prompt
(required because nbkp runs over SSH / in inactive sessions, where udisks
would otherwise demand admin authentication).

See docs/internals.md § "Why polkit-only".
"""

import json
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from enum import StrEnum, auto
from textwrap import dedent

from nbkp.config import UdisksMountConfig, VeraCryptEncryptionConfig, Volume

POLKIT_RULES_PATH = "/etc/polkit-1/rules.d/50-nbkp.rules"

# What any volume needs. Why each one, and why the mount and unlock halves stay
# symmetric: see "Why polkit-only" in docs/internals.md.
UDISKS_ACTIONS = [
    "org.freedesktop.udisks2.filesystem-mount",
    "org.freedesktop.udisks2.filesystem-mount-system",
    "org.freedesktop.udisks2.filesystem-mount-other-seat",
    "org.freedesktop.udisks2.filesystem-unmount-others",
]


class UdisksFeature(StrEnum):
    """What a volume uses of udisks that takes more permissions than mounting does."""

    FIXED_PATH = auto()
    ENCRYPTION = auto()
    DISK_IMAGE = auto()
    LVM = auto()
    INNER_PARTITION = auto()


FEATURE_ACTIONS: Mapping[UdisksFeature, tuple[str, ...]] = {
    # The path is that of its fstab entry.
    UdisksFeature.FIXED_PATH: ("org.freedesktop.udisks2.filesystem-fstab",),
    UdisksFeature.ENCRYPTION: (
        "org.freedesktop.udisks2.encrypted-unlock",
        "org.freedesktop.udisks2.encrypted-unlock-system",
        "org.freedesktop.udisks2.encrypted-unlock-other-seat",
        "org.freedesktop.udisks2.encrypted-unlock-crypttab",
        "org.freedesktop.udisks2.encrypted-lock-others",
    ),
    UdisksFeature.DISK_IMAGE: (
        "org.freedesktop.udisks2.loop-setup",
        "org.freedesktop.udisks2.loop-delete-others",
    ),
    UdisksFeature.INNER_PARTITION: (
        "org.freedesktop.udisks2.rescan",
        "org.freedesktop.udisks2.loop-setup",
        "org.freedesktop.udisks2.loop-delete-others",
    ),
}
"""The actions each feature needs, whatever they are asked for."""

# udisks has a single action for LVM, which also covers creating and deleting any
# logical volume. The message it would show tells what is asked for. It has not
# changed since udisks 2.9, and polkit gets it untranslated.
_LVM_CONDITION = """\
    // Opens and closes logical volumes. Does not create, resize or delete them.
    if (action.id == "org.freedesktop.udisks2.lvm2.manage-lvm" &&
        ["Authentication is required to activate a logical volume",
         "Authentication is required to deactivate a logical volume"
        ].indexOf(action.lookup("polkit.message")) > -1) {
        return polkit.Result.YES;
    }
"""

# Prints the id that the kernel has for the device mapper device named $1.
_KERNEL_ID_SCRIPT = (
    "for d in /sys/class/block/dm-*/dm; do"
    ' if [ "/dev/mapper/$(cat "$d/name")" = "$1" ]; then cat "$d/uuid"; fi; done'
)


def opened_ids(volume: Volume) -> tuple[str, ...]:
    """
    Return how the kernel ids start of what *volume* needs opened, once unlocked.

    Only partitions inside a volume need that.
    """
    match volume.mount:
        case UdisksMountConfig(
            volume_uuid=str(),
            encryption=VeraCryptEncryptionConfig(),
        ):
            # A VeraCrypt volume has no UUID.
            return ("CRYPT-TCRYPT-",)
        case UdisksMountConfig(volume_uuid=str(), device_uuid=str() as uuid):
            digits = uuid.replace("-", "").lower()
            return (f"CRYPT-LUKS1-{digits}-", f"CRYPT-LUKS2-{digits}-")
        case _:
            return ()


def _open_condition(opened: Collection[str]) -> str:
    # udisks has a single action to open any disk. It tells which one by its name, which
    # a label or crypttab can choose, so what it is comes from the kernel.
    return f"""\
    // Opens the unlocked volumes that hold partitions, and no other disk.
    if (action.id.indexOf("org.freedesktop.udisks2.open-device") == 0) {{
        var id = polkit.spawn(["sh", "-c",
            {json.dumps(_KERNEL_ID_SCRIPT)},
            "sh", action.lookup("device")]);
        if ({json.dumps(sorted(opened))}.some(function(start) {{
            return id.indexOf(start) == 0;
        }})) {{
            return polkit.Result.YES;
        }}
    }}
"""


def features_of(volume: Volume) -> frozenset[UdisksFeature] | None:
    """
    Return what *volume* uses of udisks beyond mounting a drive.

    ``None`` when udisks does not mount it.
    """
    mount = volume.mount
    if not isinstance(mount, UdisksMountConfig):
        return None
    uses = {
        UdisksFeature.FIXED_PATH: volume.path is not None,
        UdisksFeature.ENCRYPTION: mount.encryption is not None,
        UdisksFeature.DISK_IMAGE: mount.image is not None,
        UdisksFeature.LVM: mount.logical_volume is not None,
        UdisksFeature.INNER_PARTITION: mount.volume_uuid is not None,
    }
    return frozenset(feature for feature, used in uses.items() if used)


@dataclass(frozen=True)
class AuthRuleBlock:
    """A single auth-rule file to install: human name, target path, body."""

    name: str
    path: str
    content: str

    @property
    def install_hint(self) -> str:
        """Return the line telling the user where to install the file."""
        return f"Install to: {self.path}"


def generate_polkit_rules(
    grants: Mapping[str, Collection[UdisksFeature]],
    opened: Collection[str] = (),
) -> str:
    """
    Generate the polkit rules file of one host.

    *grants* are the users to authorize, each with the features its volumes use there.
    *opened* are the :func:`opened_ids` of the volumes, for the users that open some.

    Values are embedded as JSON literals (valid JavaScript), so a user name
    containing a quote or backslash cannot break out of the string and alter
    the rule.
    """
    header = dedent(f"""\
        // Generated by nbkp disks setup-auth
        // Install to: {POLKIT_RULES_PATH}
    """)
    return header + "".join(
        _rule_for(user, features, opened) for user, features in grants.items()
    )


def _rule_for(
    user: str,
    features: Collection[UdisksFeature],
    opened: Collection[str],
) -> str:
    actions = [
        *UDISKS_ACTIONS,
        *(
            a
            for f in UdisksFeature
            if f in features
            for a in FEATURE_ACTIONS.get(f, ())
        ),
    ]
    # Indented by hand: dedent would trip over the lines of the list.
    listed = (
        json.dumps(list(dict.fromkeys(actions)), indent=8).removesuffix("]") + "    ]"
    )
    return (
        "polkit.addRule(function(action, subject) {\n"
        f"    if (subject.user != {json.dumps(user)}) {{\n"
        "        return polkit.Result.NOT_HANDLED;\n"
        "    }\n"
        "    // Those in -others are to close what another user opened, which"
        " `umount: always`\n"
        "    // and `nbkp disks umount` do.\n"
        f"    var actions = {listed};\n"
        "    if (actions.indexOf(action.id) > -1) {\n"
        "        return polkit.Result.YES;\n"
        "    }\n"
        + (_LVM_CONDITION if UdisksFeature.LVM in features else "")
        + (_open_condition(opened) if UdisksFeature.INNER_PARTITION in features else "")
        + "    return polkit.Result.NOT_HANDLED;\n"
        "});\n"
    )
