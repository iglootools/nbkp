"""Finding, opening and closing a VeraCrypt volume in a file."""

import re
import subprocess
from dataclasses import dataclass

from nbkp.config import VeraCryptMountConfig
from nbkp.mountengine.errors import DeviceProbeError
from nbkp.mountengine.macos import (
    MacosEngine,
    RunFn,
    TargetState,
    read_attached_images,
    same_place,
)
from nbkp.mountengine.results import LifecycleFailure
from nbkp.mountengine.veracrypt.checks import VERACRYPT

_COMMAND = [VERACRYPT, "--text", "--non-interactive"]
_LIST = "VeraCrypt --list"

# Such as `1: '/Users/me/my photos.hc' /dev/disk4 -`. A path without a space has no
# quotes.
_LISTED = re.compile(r"\d+: (?:'(?P<quoted>.+)'|(?P<plain>\S+)) (?P<device>/dev/\S+)")

# In the path of the image through which macOS sees any open volume.
_OPEN_VOLUME = ".veracrypt_aux_mnt"
_FAILED = 1


@dataclass(frozen=True)
class VeraCryptVolume:
    """
    A VeraCrypt volume in a file.

    VeraCrypt shows its decrypted content to macOS as a disk image, which is then
    mounted like any other.
    """

    config: VeraCryptMountConfig

    @property
    def passphrase_id(self) -> str | None:
        """Return the id of the password that unlocks it."""
        return self.config.passphrase_id

    @property
    def absent(self) -> LifecycleFailure:
        """Return the path that no volume is at."""
        return LifecycleFailure(image=self.config.image)

    def read(self, run: RunFn) -> TargetState:
        """Return its state, from the volumes that VeraCrypt lists as open."""
        if run(["test", "-e", self.config.image]).returncode != 0:
            return TargetState(present=False)
        listed = run([*_COMMAND, "--list"])
        images = read_attached_images(run)
        # It fails when no volume is open, and says so in the language of the user.
        # macOS then has no such image either, which tells it from a real failure.
        none_open = listed.returncode == _FAILED and not any(
            _OPEN_VOLUME in image.path for image in images
        )
        if listed.returncode != 0 and not none_open:
            raise _unreadable(listed)
        device = self._device_in(listed.stdout)
        if device is None:
            return TargetState(present=True, unlocked=False)
        attached = next((i for i in images if device in i.devices), None)
        return TargetState(
            present=True,
            unlocked=True,
            device=attached.volume if attached is not None else None,
            closable=self.config.image,
            mountpoint=attached.mountpoint if attached is not None else None,
        )

    def _device_in(self, listed: str) -> str | None:
        """Return the device of this volume in what VeraCrypt listed, if it is open."""
        return next(
            (
                match["device"]
                for match in map(_LISTED.match, listed.splitlines())
                if match is not None
                and same_place(match["quoted"] or match["plain"], self.config.image)
            ),
            None,
        )

    def open_command(self) -> list[str]:
        """Return the command that opens it without mounting it."""
        return [
            *(*_COMMAND, "--stdin", "--filesystem=none"),
            *(*build_open_options(self.config.pim), "--mount", self.config.image),
        ]

    def close_command(self, closable: str) -> list[str]:
        """Return the command that closes it."""
        return [*_COMMAND, "--dismount", closable]


def build_open_options(pim: int | None) -> list[str]:
    """Return the options that answer all VeraCrypt would ask but the password."""
    # 0 stands for its default.
    return [f"--pim={pim or 0}", "--keyfiles=", "--protect-hidden=no"]


def _unreadable(listed: subprocess.CompletedProcess[str]) -> DeviceProbeError:
    return DeviceProbeError(_LIST, listed.returncode, listed.stderr.strip())


def veracrypt_engine(config: VeraCryptMountConfig) -> MacosEngine:
    """Return the engine that mounts the volume *config* names."""
    return MacosEngine(VeraCryptVolume(config))
