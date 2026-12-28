"""Tests for comparing the volumes of a Mac with the config."""

from collections.abc import Mapping

import pytest

from nbkp.config import ApfsMountConfig, DiskImageMountConfig, VeraCryptMountConfig
from nbkp.mountengine.comparison import CheckOutcome, DriveField, FieldCheck
from nbkp.mountengine.errors import DeviceProbeError
from nbkp.mountengine.veracrypt.checks import VERACRYPT
from tests.fakes import FakeCommandRunner, completed
from tests.mountengine._macos import (
    FakeMac,
    engine_for,
    holding,
    macos_volume,
    plist,
)

_UUID = "382A284C-D39A-4DB0-A9F8-AEE8A85F0594"
_OTHER = "1653E897-6197-4423-BF49-60F2D8C94A77"
_IMAGE = "/Users/me/docs.dmg"
_DEVICE = "/dev/disk4s1"

type _Mount = ApfsMountConfig | DiskImageMountConfig | VeraCryptMountConfig


def _compare(
    mount: _Mount,
    commands: FakeCommandRunner,
) -> dict[DriveField, CheckOutcome] | None:
    fields = _fields(mount, commands)
    return None if fields is None else {f.field: f.outcome for f in fields}


def _fields(
    mount: _Mount,
    commands: FakeCommandRunner,
) -> tuple[FieldCheck, ...] | None:
    volume = macos_volume(mount)
    return engine_for(volume).compare(volume, {}, run=FakeMac(commands))


def _attached(
    info: Mapping[str, object],
    *,
    encrypted: bool,
    path: str = _IMAGE,
) -> FakeCommandRunner:
    """Return a Mac with an image attached that holds one volume."""
    image = {
        "image-path": path,
        "image-encrypted": encrypted,
        "system-entities": [{"dev-entry": _DEVICE}],
    }
    return holding({_DEVICE: info}).on("hdiutil", returns=plist({"images": [image]}))


class TestApfs:
    @pytest.mark.parametrize(
        ("info", "outcome"),
        [
            ({"FileVault": True}, CheckOutcome.OK),
            ({"Locked": True}, CheckOutcome.OK),
            # The Mac encrypts its own disk, which unlocks by itself.
            ({"FileVault": False, "Encryption": True}, CheckOutcome.MISMATCH),
        ],
    )
    def test_the_encryption(
        self,
        info: Mapping[str, object],
        outcome: CheckOutcome,
    ) -> None:
        mount = ApfsMountConfig(volume_uuid=_UUID, passphrase_id="p")

        assert _compare(mount, holding({_UUID: info})) == {
            DriveField.VOLUME_UUID: CheckOutcome.OK,
            DriveField.ENCRYPTION: outcome,
        }

    def test_without_a_passphrase_id_its_encryption_is_not_compared(self) -> None:
        """MacOS can have unlocked it, from its own keychain."""
        mount = ApfsMountConfig(volume_uuid=_UUID)

        assert _compare(mount, holding({_UUID: {"FileVault": True}})) == {
            DriveField.VOLUME_UUID: CheckOutcome.OK,
        }

    def test_a_drive_that_is_not_there(self) -> None:
        error = {"Error": True, "ErrorMessage": f"Could not find disk: {_UUID}"}

        assert (
            _compare(ApfsMountConfig(volume_uuid=_UUID), holding({_UUID: error}))
            is None
        )

    def test_one_that_cannot_be_read(self) -> None:
        error = {"Error": True, "ErrorMessage": "boom"}

        with pytest.raises(DeviceProbeError, match="boom"):
            _compare(ApfsMountConfig(volume_uuid=_UUID), holding({_UUID: error}))


class TestDiskImage:
    def test_all_that_the_config_can_say(self) -> None:
        mount = DiskImageMountConfig(
            image=_IMAGE,
            passphrase_id="outer",
            volume_uuid=_UUID,
            volume_passphrase_id="inner",
        )
        commands = _attached({"VolumeUUID": _UUID, "FileVault": True}, encrypted=True)

        assert _compare(mount, commands) == {
            DriveField.IMAGE: CheckOutcome.OK,
            DriveField.ENCRYPTION: CheckOutcome.OK,
            DriveField.VOLUME_UUID: CheckOutcome.OK,
            DriveField.VOLUME_ENCRYPTION: CheckOutcome.OK,
        }

    def test_neither_is_encrypted(self) -> None:
        mount = DiskImageMountConfig(
            image=_IMAGE,
            passphrase_id="outer",
            volume_uuid=_UUID,
            volume_passphrase_id="inner",
        )

        found = _compare(mount, _attached({"VolumeUUID": _UUID}, encrypted=False))

        assert found is not None
        assert {f for f, o in found.items() if o is CheckOutcome.MISMATCH} == {
            DriveField.ENCRYPTION,
            DriveField.VOLUME_ENCRYPTION,
        }

    def test_another_volume_is_in_it(self) -> None:
        mount = DiskImageMountConfig(image=_IMAGE, volume_uuid=_UUID)
        info = {"VolumeUUID": _OTHER, "VolumeName": "photos"}

        fields = _fields(mount, _attached(info, encrypted=False))

        assert fields is not None
        assert fields[-1].outcome is CheckOutcome.MISMATCH
        assert fields[-1].found == f"photos ({_OTHER})"

    def test_one_that_is_not_attached(self) -> None:
        commands = _attached({}, encrypted=False, path="/Users/me/other.dmg")

        assert _compare(DiskImageMountConfig(image=_IMAGE), commands) is None


class TestVeraCrypt:
    _MOUNT = VeraCryptMountConfig(image=_IMAGE, passphrase_id="p", volume_uuid=_UUID)

    def _mac(self, uuid: str, open_file: str = _IMAGE) -> FakeCommandRunner:
        listed = completed(stdout=f"1: {open_file} {_DEVICE} -\n")
        # The path that macOS has for it is VeraCrypt's own.
        return _attached(
            {"VolumeUUID": uuid},
            encrypted=False,
            path="/private/var/.veracrypt_aux_mnt-b/volume.dmg",
        ).on(VERACRYPT, returns=listed)

    @pytest.mark.parametrize(
        ("uuid", "outcome"),
        [(_UUID, CheckOutcome.OK), (_OTHER, CheckOutcome.MISMATCH)],
    )
    def test_the_volume_in_an_open_one(self, uuid: str, outcome: CheckOutcome) -> None:
        assert _compare(self._MOUNT, self._mac(uuid)) == {
            DriveField.IMAGE: CheckOutcome.OK,
            DriveField.ENCRYPTION: CheckOutcome.OK,
            DriveField.VOLUME_UUID: outcome,
        }

    def test_one_that_is_not_open(self) -> None:
        assert _compare(self._MOUNT, self._mac(_UUID, "/Users/me/other.hc")) is None
