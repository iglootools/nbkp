"""Tests for compacting a disk image, before mounting it and on demand."""

import subprocess

import pytest
from pydantic import SecretStr

from nbkp.config import CredentialId, DiskImageMountConfig, LocalVolume
from nbkp.credentials import CredentialError, CredentialErrorKind
from nbkp.mountengine.diskimage.compaction import compact_image
from nbkp.mountengine.macos import bind_run
from nbkp.mountengine.results import (
    CompactFailureKind,
    CompactResult,
    MountFailureKind,
)
from tests.fakes import FakeCommandRunner, completed
from tests.mountengine._macos import (
    FakeMac,
    holding,
    macos_volume,
    mount,
    plist,
    readings,
)

_IMAGE = "/Users/me/docs.sparsebundle"
_COMPACT = ["hdiutil", "compact", "-stdinpass", _IMAGE]
_ATTACH = [
    *("diskutil", "image", "attach", "--stdinpassphrase", "--noMount"),
    _IMAGE,
]
_MOUNT = ["diskutil", "mount", "/dev/disk4s1"]
_DISK = {"dev-entry": "/dev/disk4"}
_VOLUME = {"dev-entry": "/dev/disk4s1"}


def _images(*entities: dict[str, str]) -> subprocess.CompletedProcess[str]:
    images = [{"image-path": _IMAGE, "system-entities": entities}] if entities else []
    return plist({"images": images})


_DETACHED = _images()
_ATTACHED = _images(_DISK, _VOLUME)
_MOUNTED = _images(_DISK, {**_VOLUME, "mount-point": "/Volumes/docs"})
_COMPACTED = completed(
    stdout=(
        "Starting to compact…\nReclaiming free space…\n"
        "Reclaimed 754.6 MB out of 4.6 GB possible.\n"
    ),
)
_REFUSED = completed(1, stderr="hdiutil: compact failed - Authentication error\n")


def _mac(
    *states: subprocess.CompletedProcess[str],
    compact: subprocess.CompletedProcess[str] = _COMPACTED,
    power: str = "Now drawing from 'AC Power'\n",
) -> FakeMac:
    commands = holding({"/dev/disk4s1": {"VolumeUUID": "A", "VolumeName": "docs"}})
    return FakeMac(
        commands.on("hdiutil", "info", returns=readings(_IMAGE, *states))
        .on("hdiutil", "compact", returns=compact)
        .on("pmset", returns=completed(stdout=power)),
    )


def _config(image: str = _IMAGE, **keys: object) -> DiskImageMountConfig:
    return DiskImageMountConfig.model_validate(
        {"image": image, "passphrase-id": "docs", **keys},
    )


def _volume(config: DiskImageMountConfig | None = None) -> LocalVolume:
    return macos_volume(config or _config(), path="/Volumes/docs")


def _compacted(mac: FakeMac) -> list[list[str]]:
    return mac.commands.commands_starting_with("hdiutil", "compact")


def _steps(mac: FakeMac) -> list[list[str]]:
    """Return what was done to the image, in order."""
    return [c for c in mac.commands.commands if c in (_COMPACT, _ATTACH, _MOUNT)]


class TestBeforeMounting:
    def test_compacts_then_attaches_then_mounts(self) -> None:
        mac = _mac(_DETACHED, _DETACHED, _ATTACHED, _MOUNTED)

        result, _ = mount(_volume(), mac)

        assert result.success, result
        assert _steps(mac) == [_COMPACT, _ATTACH, _MOUNT]
        assert result.compaction == CompactResult(_IMAGE, reclaimed="754.6 MB")

    @pytest.mark.parametrize("found", [_ATTACHED, _MOUNTED])
    def test_leaves_an_image_in_use_alone(
        self,
        found: subprocess.CompletedProcess[str],
    ) -> None:
        mac = _mac(found, _MOUNTED)

        result, _ = mount(_volume(), mac)

        assert result.success, result
        assert result.compaction is None
        assert _compacted(mac) == []

    @pytest.mark.parametrize(
        "config",
        [_config(compact=False), _config("/i.dmg"), _config("/i.dmg", compact=True)],
    )
    def test_does_not_compact_when_turned_off_or_impossible(
        self,
        config: DiskImageMountConfig,
    ) -> None:
        mac = _mac(_DETACHED)

        mount(_volume(config), mac)

        assert _compacted(mac) == []

    def test_leaves_a_sparse_image_to_the_command(self) -> None:
        # Losing power while one is compacted can damage it.
        mac = _mac(_DETACHED)

        mount(
            macos_volume(DiskImageMountConfig(image="/Users/me/docs.sparseimage")),
            mac,
        )

        assert _compacted(mac) == []

    def test_a_failure_does_not_fail_the_mount(self) -> None:
        failed = completed(1, stderr="hdiutil: compact failed - No space left")
        mac = _mac(_DETACHED, _DETACHED, _ATTACHED, _MOUNTED, compact=failed)

        result, _ = mount(_volume(), mac)

        assert result.success, result
        assert result.compaction is not None
        reason = result.compaction.failure_reason
        assert reason is CompactFailureKind.COMPACT_FAILED

    def test_a_refused_passphrase_is_not_tried_again(self) -> None:
        mac = _mac(_DETACHED, compact=_REFUSED)

        result, _ = mount(_volume(), mac)

        assert result.failure_reason is MountFailureKind.UNLOCK_FAILED
        assert _steps(mac) == [_COMPACT]

    def test_an_encrypted_image_without_a_passphrase_id(self) -> None:
        mac = _mac(_DETACHED, compact=_REFUSED)

        result, _ = mount(
            macos_volume(DiskImageMountConfig(image=_IMAGE)),
            mac,
        )

        assert result.failure_reason is MountFailureKind.PASSPHRASE_ID_MISSING
        assert _steps(mac) == [_COMPACT]

    def test_asks_once_for_a_passphrase_that_is_not_there(self) -> None:
        asked: list[CredentialId] = []

        def missing(passphrase_id: CredentialId) -> SecretStr:
            asked.append(passphrase_id)
            raise CredentialError(
                CredentialErrorKind.NOT_FOUND,
                credential_id=passphrase_id,
            )

        result, _ = mount(_volume(), _mac(_DETACHED), missing)

        assert result.failure_reason is MountFailureKind.PASSPHRASE_NOT_AVAILABLE
        assert asked == ["docs"]


def _compact(mac: FakeMac, image: str = _IMAGE) -> tuple[CompactResult, list[float]]:
    waits: list[float] = []
    config = _config(image) if "bundle" in image else DiskImageMountConfig(image=image)
    result = compact_image(
        config,
        lambda _: SecretStr("secret"),
        bind_run(_volume(), {}, mac),
        sleep=waits.append,
    )
    return result, waits


class TestCompactImage:
    def test_gives_the_passphrase_on_stdin_only(self) -> None:
        mac = _mac(_DETACHED)

        _compact(mac)

        [call] = [c for c in mac.commands.calls if c.cmd == _COMPACT]
        assert call.stdin == "secret"
        assert not any("secret" in arg for c in mac.commands.calls for arg in c.cmd)

    @pytest.mark.parametrize("state", [_ATTACHED, _MOUNTED])
    def test_refuses_an_image_that_is_attached(
        self,
        state: subprocess.CompletedProcess[str],
    ) -> None:
        mac = _mac(state)

        result, _ = _compact(mac)

        assert result.failure_reason is CompactFailureKind.ATTACHED
        assert _compacted(mac) == []

    def test_waits_for_the_power_cable(self) -> None:
        mac = _mac(_DETACHED, power="Now drawing from 'Battery Power'\n")

        result, _ = _compact(mac)

        assert result.failure_reason is CompactFailureKind.ON_BATTERY
        assert _compacted(mac) == []

    def test_an_image_that_does_not_exist(self) -> None:
        mac = FakeMac(FakeCommandRunner().on("test", returns=completed(1)))

        result, _ = _compact(mac)

        assert result.failure_reason is CompactFailureKind.IMAGE_NOT_FOUND

    def test_an_image_that_cannot_shrink(self) -> None:
        result, _ = _compact(_mac(_DETACHED), "/Users/me/docs.dmg")

        assert result.failure_reason is CompactFailureKind.NOT_COMPACTABLE

    def test_compacts_a_sparse_image(self) -> None:
        result, _ = _compact(_mac(_DETACHED), "/Users/me/docs.sparseimage")

        assert result.success, result

    def test_images_that_cannot_be_listed(self) -> None:
        # An image that is in use would look closed.
        mac = _mac(completed(1, stderr="hdiutil: info failed"))

        result, _ = _compact(mac)

        assert result.failure_reason is CompactFailureKind.PROBE_FAILED
        assert _compacted(mac) == []

    def test_a_host_that_is_no_mac(self) -> None:
        result, _ = _compact(_mac(completed(127, stderr="hdiutil: not found")))

        assert result.failure_reason is CompactFailureKind.TOOL_NOT_AVAILABLE

    def test_waits_for_macos_to_release_an_image_it_stopped_compacting(self) -> None:
        result, waits = _compact(_mac(_DETACHED, compact=completed(137)))

        assert result.failure is not None
        assert result.failure.timed_out is True
        assert waits == [2.0]

    def test_an_answer_without_the_space_freed(self) -> None:
        result, _ = _compact(_mac(_DETACHED, compact=completed()))

        assert result == CompactResult(_IMAGE)
