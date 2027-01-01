"""Tests for mount and encryption config models."""

from pathlib import Path
from typing import Any, ClassVar

import pytest
from pydantic import ValidationError

from nbkp.config import (
    ApfsMountConfig,
    Config,
    ConfigValidationErrorKind,
    CredentialProvider,
    DiskImageMountConfig,
    DriveConfig,
    FscryptMountConfig,
    GocryptfsMountConfig,
    LocalVolume,
    LuksEncryptionConfig,
    RemoteVolume,
    RsyncSyncConfig,
    SyncEndpoint,
    UdisksMountConfig,
    UmountPolicy,
    VeraCryptEncryptionConfig,
    VeraCryptMountConfig,
    resolve_endpoint_path,
)
from nbkp.config.output import format_mount_summary, format_validation_problem


def _error_types(error: ValidationError) -> set[str]:
    return {err["type"] for err in error.errors()}


class TestMountConfig:
    def test_unencrypted_mount(self) -> None:
        mount = UdisksMountConfig(device_uuid="5941f273-f73c-44c5-a3ef-fae7248db1b6")
        assert mount.device_uuid == "5941f273-f73c-44c5-a3ef-fae7248db1b6"
        assert mount.encryption is None

    def test_encrypted_mount(self) -> None:
        mount = UdisksMountConfig(
            device_uuid="5941f273-f73c-44c5-a3ef-fae7248db1b6",
            encryption=LuksEncryptionConfig(
                passphrase_id="seagate8tb",
            ),
        )
        assert mount.encryption is not None
        assert mount.encryption.type == "luks"
        assert mount.encryption.passphrase_id == "seagate8tb"

    def test_volumes_are_left_as_they_were_found_by_default(self) -> None:
        mc = UdisksMountConfig(device_uuid="5941f273-f73c-44c5-a3ef-fae7248db1b6")
        assert mc.umount is UmountPolicy.RESTORE

    @pytest.mark.parametrize("policy", ["restore", "always", "never"])
    def test_umount_policy_is_read_from_the_config(self, policy: str) -> None:
        mc = UdisksMountConfig.model_validate(
            {
                "engine": "udisks",
                "device-uuid": "5941f273-f73c-44c5-a3ef-fae7248db1b6",
                "umount": policy,
            },
        )
        assert mc.umount == policy

    @pytest.mark.parametrize("image", ["docs.img", "~/docs.img"])
    def test_relative_image_rejected(self, image: str) -> None:
        with pytest.raises(ValidationError) as excinfo:
            UdisksMountConfig(
                device_uuid="5941f273-f73c-44c5-a3ef-fae7248db1b6",
                image=image,
            )
        assert _error_types(excinfo.value) == {ConfigValidationErrorKind.RELATIVE_IMAGE}

    @pytest.mark.parametrize("uuid", ["not-a-uuid", "1234-ABC", "1234ABCD"])
    def test_invalid_uuid_rejected(self, uuid: str) -> None:
        with pytest.raises(ValidationError) as excinfo:
            UdisksMountConfig(device_uuid=uuid)
        assert _error_types(excinfo.value) == {"string_pattern_mismatch"}

    def test_valid_uuid_formats(self) -> None:
        m1 = UdisksMountConfig(device_uuid="5941f273-f73c-44c5-a3ef-fae7248db1b6")
        assert m1.device_uuid == "5941f273-f73c-44c5-a3ef-fae7248db1b6"

    def test_uuids_are_spelled_as_the_links_of_udev(self) -> None:
        mount = UdisksMountConfig(
            device_uuid=_UUID.upper(),
            volume_uuid=_UUID.upper(),
            encryption=LuksEncryptionConfig(passphrase_id="p"),
        )
        assert (mount.device_uuid, mount.volume_uuid) == (_UUID, _UUID)


_UUID = "5941f273-f73c-44c5-a3ef-fae7248db1b6"


class TestShortDeviceUuid:
    """The ID of an exFAT volume, which has no full UUID."""

    @pytest.mark.parametrize("image", [None, "/srv/stick.img"])
    def test_exfat_is_found_by_it_as_udev_spells_it(self, image: str | None) -> None:
        mount = UdisksMountConfig(
            device_uuid="1234-abcd",
            image=image,
            drive=DriveConfig(filesystem="exfat"),
        )
        assert mount.device_uuid == "1234-ABCD"
        assert mount.is_set_up
        assert format_mount_summary(mount) == (
            "uuid:1234-ABCD" if image is None else "image:stick.img"
        )

    @pytest.mark.parametrize(
        "fields",
        [
            {},
            {"drive": {"filesystem-label": "stick"}},
            {"drive": {"filesystem": "vfat"}},
            {"drive": {"filesystem": "ext4"}},
            {
                "drive": {"filesystem": "exfat"},
                "encryption": {"type": "luks", "passphrase-id": "p"},
            },
        ],
    )
    def test_any_other_volume_needs_a_full_one(self, fields: dict[str, Any]) -> None:
        with pytest.raises(ValidationError) as excinfo:
            UdisksMountConfig.model_validate({"device-uuid": "1234-ABCD", **fields})

        [error] = excinfo.value.errors()
        assert error["type"] == ConfigValidationErrorKind.SHORT_DEVICE_UUID
        assert "1234-ABCD" in format_validation_problem(
            ConfigValidationErrorKind.SHORT_DEVICE_UUID,
            error.get("ctx", {}),
        )


class TestVeraCryptOnUdisks:
    @pytest.mark.parametrize(
        "where",
        [
            {"image": "/srv/backup.hc"},
            {"partition-uuid": _UUID},
            {"partition-uuid": "a3afac02-02"},
            {"image": "/srv/drive.img", "partition-uuid": _UUID},
        ],
    )
    def test_is_found_by_its_image_or_its_partition(
        self,
        where: dict[str, str],
    ) -> None:
        mount = UdisksMountConfig.model_validate(
            {
                "engine": "udisks",
                **where,
                "encryption": {"type": "veracrypt", "passphrase-id": "vc", "pim": 600},
            },
        )
        assert isinstance(mount.encryption, VeraCryptEncryptionConfig)
        assert mount.encryption.pim == 600
        assert mount.unlock_passphrase_ids == ("vc",)

    @pytest.mark.parametrize(
        ("where", "encryption", "error"),
        [
            ({}, "veracrypt", ConfigValidationErrorKind.VERACRYPT_LOCATION),
            (
                {"image": "/srv/b.hc", "device-uuid": _UUID},
                "veracrypt",
                ConfigValidationErrorKind.VERACRYPT_LOCATION,
            ),
            (
                {"image": "/srv/b.img"},
                "luks",
                ConfigValidationErrorKind.DEVICE_UUID_REQUIRED,
            ),
            ({}, None, ConfigValidationErrorKind.DEVICE_UUID_REQUIRED),
            (
                {"device-uuid": _UUID, "partition-uuid": _UUID},
                "luks",
                ConfigValidationErrorKind.PARTITION_UUID_UNUSED,
            ),
            (
                {"device-uuid": _UUID, "logical-volume": "vg/lv"},
                None,
                ConfigValidationErrorKind.LOGICAL_VOLUME_LOCATION,
            ),
            (
                {
                    "image": "/srv/b.img",
                    "device-uuid": _UUID,
                    "logical-volume": "vg/lv",
                },
                None,
                ConfigValidationErrorKind.LOGICAL_VOLUME_LOCATION,
            ),
            (
                {"device-uuid": _UUID, "volume-uuid": _UUID},
                None,
                ConfigValidationErrorKind.INNER_VOLUME_LOCATION,
            ),
            (
                {
                    "device-uuid": _UUID,
                    "volume-uuid": _UUID,
                    "logical-volume": "vg/lv",
                },
                "luks",
                ConfigValidationErrorKind.INNER_VOLUME_LOCATION,
            ),
        ],
    )
    def test_each_encryption_has_its_own_way_to_find_the_volume(
        self,
        where: dict[str, str],
        encryption: str | None,
        error: ConfigValidationErrorKind,
    ) -> None:
        fields: dict[str, Any] = {"engine": "udisks", **where}
        if encryption is not None:
            fields["encryption"] = {"type": encryption, "passphrase-id": "vc"}
        with pytest.raises(ValidationError) as excinfo:
            UdisksMountConfig.model_validate(fields)
        assert _error_types(excinfo.value) == {error}

    @pytest.mark.parametrize(
        "where",
        [
            {"image": "/srv/b.hc", "encryption": {"type": "veracrypt"}},
            {"partition-uuid": _UUID, "encryption": {"type": "veracrypt"}},
            {"device-uuid": _UUID, "encryption": {"type": "luks"}},
            {"image": "/srv/b.img"},
            {"image": "/srv/b.img", "partition-uuid": _UUID},
        ],
    )
    def test_lvm_is_in_an_encrypted_volume_or_a_disk_image(
        self,
        where: dict[str, Any],
    ) -> None:
        if "encryption" in where:
            where = {
                **where,
                "encryption": {**where["encryption"], "passphrase-id": "p"},
            }
        mount = UdisksMountConfig.model_validate({**where, "logical-volume": "vg/lv"})
        assert mount.logical_volume == "vg/lv"

    @pytest.mark.parametrize("pim", [0, 2147469])
    def test_a_pim_veracrypt_refuses_is_rejected(self, pim: int) -> None:
        with pytest.raises(ValidationError):
            VeraCryptEncryptionConfig(passphrase_id="vc", pim=pim)


@pytest.mark.parametrize("name", ["docs", "vg/", "/dev/vg/lv", "vg/-lv", "vg/l v"])
def test_a_logical_volume_is_named_with_its_group(name: str) -> None:
    with pytest.raises(ValidationError):
        UdisksMountConfig(
            device_uuid=_UUID,
            encryption=LuksEncryptionConfig(passphrase_id="docs"),
            logical_volume=name,
        )


class TestDiskImageMountConfig:
    @pytest.mark.parametrize("name", ["d.dmg", "d.sparsebundle", "d.sparseimage"])
    def test_an_unencrypted_image_names_no_passphrase(self, name: str) -> None:
        mount = DiskImageMountConfig(image=f"/Users/me/{name}")
        assert mount.unlock_passphrase_ids == ()

    def test_an_encrypted_sparseimage_is_rejected(self) -> None:
        with pytest.raises(ValidationError) as excinfo:
            DiskImageMountConfig(image="/Users/me/d.sparseimage", passphrase_id="d")
        assert _error_types(excinfo.value) == {
            ConfigValidationErrorKind.UNSUPPORTED_DISK_IMAGE,
        }


class TestApfsMountConfig:
    def test_a_uuid_can_be_left_out_of_one_to_create(self) -> None:
        assert not ApfsMountConfig.model_validate({"drive": {}}).is_set_up
        assert ApfsMountConfig(volume_uuid=_UUID).is_set_up
        with pytest.raises(ValidationError) as excinfo:
            ApfsMountConfig()
        assert _error_types(excinfo.value) == {
            ConfigValidationErrorKind.APFS_VOLUME_UUID_REQUIRED,
        }


class TestVeraCryptMountConfig:
    def test_expands_the_home_directory(self) -> None:
        mount = VeraCryptMountConfig(image="~/photos.hc", passphrase_id="photos")
        assert mount.image == str(Path.home() / "photos.hc")
        assert mount.unlock_passphrase_ids == ("photos",)

    def test_a_relative_path_is_rejected(self) -> None:
        with pytest.raises(ValidationError) as excinfo:
            VeraCryptMountConfig(image="photos.hc", passphrase_id="photos")
        assert _error_types(excinfo.value) == {ConfigValidationErrorKind.RELATIVE_PATH}


class TestLuksEncryptionConfig:
    def test_type_defaults_to_luks(self) -> None:
        cfg = LuksEncryptionConfig(passphrase_id="disk1")
        assert cfg.type == "luks"

    def test_passphrase_id(self) -> None:
        cfg = LuksEncryptionConfig(passphrase_id="my-disk")
        assert cfg.passphrase_id == "my-disk"

    def test_empty_passphrase_id_rejected(self) -> None:
        with pytest.raises(ValidationError) as info:
            LuksEncryptionConfig(passphrase_id="")
        assert [e["type"] for e in info.value.errors()] == ["string_too_short"]


class TestVolumeWithMount:
    def test_local_volume_with_mount(self) -> None:
        vol = LocalVolume(
            slug="seagate8tb",
            path="/mnt/seagate8tb",
            mount=UdisksMountConfig(
                device_uuid="5941f273-f73c-44c5-a3ef-fae7248db1b6",
                encryption=LuksEncryptionConfig(passphrase_id="seagate8tb"),
            ),
        )
        assert isinstance(vol.mount, UdisksMountConfig)
        assert vol.mount.encryption is not None

    def test_local_volume_without_mount(self) -> None:
        vol = LocalVolume(slug="data", path="/mnt/data")
        assert vol.mount is None

    def test_remote_volume_with_mount(self) -> None:
        vol = RemoteVolume(
            slug="nas-encrypted",
            ssh_endpoint="nas",
            path="/mnt/seagate8tb",
            mount=UdisksMountConfig(
                device_uuid="5941f273-f73c-44c5-a3ef-fae7248db1b6",
                encryption=LuksEncryptionConfig(passphrase_id="nas-seagate8tb"),
            ),
        )
        assert vol.mount is not None

    def test_remote_volume_without_mount(self) -> None:
        vol = RemoteVolume(
            slug="nas",
            ssh_endpoint="nas",
            path="/volume1/backups",
        )
        assert vol.mount is None


class TestVolumePathRequirement:
    """``path`` is optional when mount-managed, required otherwise."""

    def test_local_path_optional_with_mount(self) -> None:
        vol = LocalVolume(
            slug="usb",
            mount=UdisksMountConfig(device_uuid="5941f273-f73c-44c5-a3ef-fae7248db1b6"),
        )
        assert vol.path is None
        assert vol.mount is not None

    def test_local_path_required_without_mount(self) -> None:
        with pytest.raises(ValidationError) as excinfo:
            LocalVolume(slug="data")
        assert _error_types(excinfo.value) == {ConfigValidationErrorKind.PATH_REQUIRED}

    def test_local_path_must_be_absolute(self) -> None:
        with pytest.raises(ValidationError) as excinfo:
            LocalVolume(slug="data", path="backups")
        assert _error_types(excinfo.value) == {ConfigValidationErrorKind.RELATIVE_PATH}

    def test_local_tilde_path_is_absolute_once_expanded(self) -> None:
        vol = LocalVolume(slug="data", path="~/backups")
        assert vol.path is not None
        assert vol.path.startswith("/")

    def test_remote_path_optional_with_mount(self) -> None:
        vol = RemoteVolume(
            slug="nas-usb",
            ssh_endpoint="nas",
            mount=UdisksMountConfig(device_uuid="5941f273-f73c-44c5-a3ef-fae7248db1b6"),
        )
        assert vol.path is None
        assert vol.mount is not None

    def test_remote_path_required_without_mount(self) -> None:
        with pytest.raises(ValidationError) as excinfo:
            RemoteVolume(slug="nas", ssh_endpoint="nas")
        assert _error_types(excinfo.value) == {ConfigValidationErrorKind.PATH_REQUIRED}


class TestResolveEndpointPath:
    def test_joins_subdir(self) -> None:
        vol = LocalVolume(slug="data", path="/mnt/data")
        assert resolve_endpoint_path(vol, "photos") == "/mnt/data/photos"

    def test_volume_root_without_subdir(self) -> None:
        vol = LocalVolume(slug="data", path="/mnt/data")
        assert resolve_endpoint_path(vol, None) == "/mnt/data"

    def test_unresolved_mount_path_raises(self) -> None:
        vol = LocalVolume(
            slug="usb",
            mount=UdisksMountConfig(device_uuid="5941f273-f73c-44c5-a3ef-fae7248db1b6"),
        )
        with pytest.raises(ValueError, match="mount path not resolved"):
            resolve_endpoint_path(vol, "photos")


class TestCredentialProviderConfig:
    def _minimal_config(self, **kwargs: Any) -> Config:  # noqa: ANN401 -- Config's fields
        return Config(
            **kwargs,
            volumes={
                "src": LocalVolume(slug="src", path="/src"),
                "dst": LocalVolume(slug="dst", path="/dst"),
            },
            sync_endpoints={
                "ep-src": SyncEndpoint(slug="ep-src", volume="src"),
                "ep-dst": SyncEndpoint(slug="ep-dst", volume="dst"),
            },
            syncs={
                "s1": RsyncSyncConfig(slug="s1", source="ep-src", destination="ep-dst"),
            },
        )

    def test_default_provider_is_keyring(self) -> None:
        cfg = self._minimal_config()
        assert cfg.credential_provider == CredentialProvider.KEYRING

    def test_provider_prompt(self) -> None:
        cfg = self._minimal_config(credential_provider="prompt")
        assert cfg.credential_provider == CredentialProvider.PROMPT

    def test_provider_env(self) -> None:
        cfg = self._minimal_config(credential_provider="env")
        assert cfg.credential_provider == CredentialProvider.ENV

    def test_provider_command_requires_credential_command(self) -> None:
        with pytest.raises(ValidationError) as excinfo:
            self._minimal_config(credential_provider="command")
        assert _error_types(excinfo.value) == {
            ConfigValidationErrorKind.CREDENTIAL_COMMAND_REQUIRED,
        }

    def test_provider_command_with_credential_command(self) -> None:
        cfg = self._minimal_config(
            credential_provider="command",
            credential_command=["pass", "show", "nbkp/{id}"],
        )
        assert cfg.credential_provider == CredentialProvider.COMMAND
        assert cfg.credential_command == ["pass", "show", "nbkp/{id}"]

    def test_credential_command_must_contain_id_placeholder(self) -> None:
        with pytest.raises(ValidationError) as excinfo:
            self._minimal_config(
                credential_provider="command",
                credential_command=["pass", "show", "nbkp/fixed"],
            )
        assert _error_types(excinfo.value) == {
            ConfigValidationErrorKind.CREDENTIAL_COMMAND_PLACEHOLDER,
        }

    def test_credential_command_without_command_provider(self) -> None:
        # credential-command can be set with other providers
        # (ignored but valid, no error)
        cfg = self._minimal_config(
            credential_provider="keyring",
            credential_command=["pass", "show", "nbkp/{id}"],
        )
        assert cfg.credential_command is not None


def test_an_encryption_without_a_type_says_which_there_are() -> None:
    config = {"image": "/srv/docs.img", "encryption": {"passphrase-id": "docs"}}
    with pytest.raises(ValidationError) as excinfo:
        UdisksMountConfig.model_validate(config)
    assert _error_types(excinfo.value) == {
        ConfigValidationErrorKind.ENCRYPTION_TYPE_REQUIRED,
    }


@pytest.mark.parametrize("engine", ["apfs", "disk-image", "veracrypt"])
def test_a_remote_volume_refuses_the_engines_of_macos(engine: str) -> None:
    with pytest.raises(ValidationError) as excinfo:
        RemoteVolume.model_validate(
            {"slug": "v", "ssh-endpoint": "server", "mount": {"engine": engine}},
        )
    assert _error_types(excinfo.value) == {
        ConfigValidationErrorKind.MACOS_ENGINE_ON_REMOTE,
    }


def test_a_remote_volume_uses_udisks_when_it_names_no_engine() -> None:
    mount = {"device-uuid": "5941f273-f73c-44c5-a3ef-fae7248db1b6"}
    volume = RemoteVolume.model_validate(
        {"slug": "v", "ssh-endpoint": "server", "mount": mount},
    )
    assert isinstance(volume.mount, UdisksMountConfig)


class TestFscrypt:
    _MOUNT: ClassVar = {"engine": "fscrypt", "passphrase-id": "docs"}

    def test_the_folder_is_the_path_of_the_volume(self) -> None:
        volume = RemoteVolume.model_validate(
            {
                "slug": "docs",
                "ssh-endpoint": "server",
                "path": "/srv/docs",
                "mount": self._MOUNT,
            },
        )
        assert isinstance(volume.mount, FscryptMountConfig)
        assert volume.mount.unlock_passphrase_ids == ("docs",)

    def test_needs_a_path(self) -> None:
        with pytest.raises(ValidationError) as excinfo:
            LocalVolume.model_validate({"slug": "docs", "mount": self._MOUNT})
        assert _error_types(excinfo.value) == {
            ConfigValidationErrorKind.PATH_REQUIRED_BY_ENGINE,
        }


class TestGocryptfs:
    def _volume(self, **fields: object) -> RemoteVolume:
        return RemoteVolume.model_validate(
            {
                "slug": "docs",
                "ssh-endpoint": "server",
                "path": "/mnt/docs",
                "mount": {
                    "engine": "gocryptfs",
                    "encrypted-dir": "/srv/docs.encrypted/",
                    "passphrase-id": "docs",
                },
                **fields,
            },
        )

    def test_a_remote_volume_can_be_an_encrypted_folder(self) -> None:
        mount = self._volume().mount
        assert isinstance(mount, GocryptfsMountConfig)
        assert mount.encrypted_dir == "/srv/docs.encrypted"
        assert mount.unlock_passphrase_ids == ("docs",)

    def test_needs_a_path_to_show_its_files_at(self) -> None:
        with pytest.raises(ValidationError) as excinfo:
            self._volume(path=None)
        assert _error_types(excinfo.value) == {
            ConfigValidationErrorKind.PATH_REQUIRED_BY_ENGINE,
        }

    def test_the_folder_is_an_absolute_path(self) -> None:
        with pytest.raises(ValidationError) as excinfo:
            GocryptfsMountConfig(encrypted_dir="~/docs", passphrase_id="docs")
        assert _error_types(excinfo.value) == {
            ConfigValidationErrorKind.RELATIVE_FOLDER,
        }

    def test_two_volumes_cannot_be_the_same_folder(self) -> None:
        mount = GocryptfsMountConfig(encrypted_dir="/srv/docs", passphrase_id="docs")
        with pytest.raises(ValidationError) as excinfo:
            Config(
                volumes={
                    slug: LocalVolume(slug=slug, path=f"/mnt/{slug}", mount=mount)
                    for slug in ("a", "b")
                },
            )
        assert _error_types(excinfo.value) == {
            ConfigValidationErrorKind.SAME_IMAGE_VOLUME,
        }


class TestSameImage:
    """Several volumes in one disk image."""

    _OTHER_UUID = "5941f273-f73c-44c5-a3ef-fae7248db1b7"

    def _config(
        self,
        *mounts: UdisksMountConfig | VeraCryptMountConfig | DiskImageMountConfig,
    ) -> Config:
        return Config(
            volumes={
                f"vol-{n}": LocalVolume(slug=f"vol-{n}", mount=mount)
                for n, mount in enumerate(mounts)
            },
        )

    def test_each_has_a_uuid_of_its_own(self) -> None:
        config = self._config(
            UdisksMountConfig(image="/srv/a.img", device_uuid=_UUID),
            UdisksMountConfig(image="/srv/a.img", device_uuid=self._OTHER_UUID),
            UdisksMountConfig(image="/srv/copy.img", device_uuid=_UUID),
        )
        assert len(config.volumes) == 3

    def test_the_same_volume_twice_is_refused(self) -> None:
        with pytest.raises(ValidationError) as excinfo:
            self._config(
                UdisksMountConfig(image="/srv/a.img", device_uuid=_UUID),
                UdisksMountConfig(image="/srv/a.img", device_uuid=_UUID.upper()),
            )
        assert _error_types(excinfo.value) == {
            ConfigValidationErrorKind.SAME_IMAGE_VOLUME,
        }

    def test_a_container_can_hold_several_logical_volumes(self) -> None:
        def volume(name: str | None) -> UdisksMountConfig:
            return UdisksMountConfig(
                image="/srv/a.img",
                device_uuid=_UUID,
                encryption=LuksEncryptionConfig(passphrase_id="lvm"),
                logical_volume=name,
            )

        assert len(self._config(volume("vg/a"), volume("vg/b")).volumes) == 2
        for other in ("vg/a", None):
            with pytest.raises(ValidationError) as excinfo:
                self._config(volume("vg/a"), volume(other))
            assert _error_types(excinfo.value) == {
                ConfigValidationErrorKind.SAME_IMAGE_VOLUME,
            }

    def test_a_container_can_hold_several_partitions(self) -> None:
        def volume(uuid: str | None) -> UdisksMountConfig:
            return UdisksMountConfig(
                image="/srv/a.img",
                device_uuid=_UUID,
                encryption=LuksEncryptionConfig(passphrase_id="p"),
                volume_uuid=uuid,
            )

        one, two = "aaaaaaaa-1111-2222-3333-444455556666", _UUID
        assert len(self._config(volume(one), volume(two)).volumes) == 2
        for other in (one.upper(), None):
            with pytest.raises(ValidationError) as excinfo:
                self._config(volume(one), volume(other))
            assert _error_types(excinfo.value) == {
                ConfigValidationErrorKind.SAME_IMAGE_VOLUME,
            }

    def test_volumes_still_to_be_created_share_an_image(self) -> None:
        def volume(**fields: object) -> DiskImageMountConfig:
            return DiskImageMountConfig.model_validate({"image": "/a.dmg", **fields})

        new, known = {"drive": {}}, {"volume_uuid": _UUID}
        assert len(self._config(volume(**new), volume(**new)).volumes) == 2
        # Nothing says which volume of the image each is, once one of them is there.
        for other in (volume(**new, **known), volume(**known), volume()):
            with pytest.raises(ValidationError) as excinfo:
                self._config(volume(**new), other)
            assert _error_types(excinfo.value) == {
                ConfigValidationErrorKind.SAME_IMAGE_VOLUME,
            }

    def test_an_image_that_is_one_volume_is_not_shared(self) -> None:
        whole = VeraCryptMountConfig(image="/srv/a.hc", passphrase_id="vc")
        with pytest.raises(ValidationError) as excinfo:
            self._config(whole, whole)
        assert _error_types(excinfo.value) == {
            ConfigValidationErrorKind.SAME_IMAGE_VOLUME,
        }


@pytest.mark.parametrize(
    ("mount", "kind"),
    [
        ({"drive": {"disk": "sdb"}}, ConfigValidationErrorKind.RELATIVE_DISK),
        (
            {"image": "/srv/a.img", "drive": {"disk": "/dev/disk/by-id/a"}},
            ConfigValidationErrorKind.DRIVE_OF_IMAGE,
        ),
        (
            {"drive": {"encryption-label": "x"}},
            ConfigValidationErrorKind.ENCRYPTION_LABEL_UNUSED,
        ),
    ],
)
def test_a_drive_description_that_makes_no_sense_is_refused(
    mount: dict[str, object],
    kind: ConfigValidationErrorKind,
) -> None:
    with pytest.raises(ValidationError) as excinfo:
        UdisksMountConfig.model_validate({"device-uuid": _UUID, **mount})

    [error] = excinfo.value.errors()
    assert error["type"] == kind
    assert format_validation_problem(kind, error.get("ctx", {}))


class TestDriveThatIsNotSetUp:
    """A drive that the config describes before it has a UUID."""

    def test_can_be_described_by_its_disk_or_a_label(self) -> None:
        for drive in ({"disk": "/dev/sdb"}, {"filesystem-label": "data"}):
            mount = UdisksMountConfig.model_validate({"drive": drive})
            assert not mount.is_set_up

    @pytest.mark.parametrize("mount", [{}, {"drive": {"filesystem": "ext4"}}])
    def test_must_say_enough_to_find_it(self, mount: dict[str, object]) -> None:
        with pytest.raises(ValidationError) as excinfo:
            UdisksMountConfig.model_validate(mount)
        assert _error_types(excinfo.value) == {
            ConfigValidationErrorKind.DEVICE_UUID_REQUIRED,
        }

    def test_a_partition_uuid_names_a_filesystem_without_one(self) -> None:
        assert UdisksMountConfig(partition_uuid=_UUID).is_set_up
