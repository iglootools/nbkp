"""Tests for nbkp.disks.plan: the dry-run plan of the mount lifecycle."""

from nbkp.config import (
    Config,
    DiskImageMountConfig,
    LocalVolume,
    LuksEncryptionConfig,
    MountConfig,
    UdisksMountConfig,
    Volume,
    VolumeSlug,
)
from nbkp.disks.plan import (
    MountAction,
    MountProbeFn,
    PlanReason,
    PlanReasonKind,
    VolumePlan,
    plan_lifecycle,
)
from nbkp.mountengine.capabilities import MountCapabilities
from nbkp.mountengine.results import MountFailureKind
from nbkp.remote.endpoints import ResolvedEndpoints

_COMPACT = MountAction.COMPACT
_UNLOCK, _MOUNT = MountAction.UNLOCK, MountAction.MOUNT
_UNMOUNT, _LOCK = MountAction.UNMOUNT, MountAction.LOCK
_ATTACH, _DETACH = MountAction.ATTACH, MountAction.DETACH


def _volume(slug: str, *, encrypted: bool = True) -> LocalVolume:
    encryption = LuksEncryptionConfig(passphrase_id=slug) if encrypted else None
    return LocalVolume(
        slug=slug,
        path=f"/mnt/{slug}",
        mount=UdisksMountConfig(
            device_uuid=f"00000000-0000-0000-0000-00000000000{len(slug)}",
            encryption=encryption,
        ),
    )


def _config(*volumes: LocalVolume) -> Config:
    return Config(volumes={v.slug: v for v in volumes})


def _probe(states: dict[str, MountCapabilities | Exception]) -> MountProbeFn:
    def probe(
        volume: Volume,
        _mount: MountConfig,
        _resolved: ResolvedEndpoints,
    ) -> MountCapabilities:
        match states[volume.slug]:
            case Exception() as error:
                raise error
            case caps:
                return caps

    return probe


def _plan(
    config: Config,
    states: dict[str, MountCapabilities | Exception],
    *,
    mounting: bool,
    names: list[VolumeSlug] | None = None,
) -> list[VolumePlan]:
    return plan_lifecycle(
        config,
        {},
        mounting=mounting,
        names=names,
        probe=_probe(states),
    )


_LOCKED = MountCapabilities(device_present=True, unlocked=False, mounted=False)
_UNLOCKED_ONLY = MountCapabilities(
    device_present=True,
    unlocked=True,
    mounted=False,
)
_MOUNTED = MountCapabilities(
    device_present=True,
    unlocked=True,
    mounted=True,
    effective_path="/mnt/enc",
)
_ABSENT = MountCapabilities(device_present=False)


class TestMountPlan:
    def test_locked_drive_is_unlocked_then_mounted(self) -> None:
        [plan] = _plan(_config(_volume("enc")), {"enc": _LOCKED}, mounting=True)
        assert plan == VolumePlan(VolumeSlug("enc"), (_UNLOCK, _MOUNT))

    def test_unlocked_but_not_mounted_is_only_mounted(self) -> None:
        [plan] = _plan(_config(_volume("enc")), {"enc": _UNLOCKED_ONLY}, mounting=True)
        assert plan == VolumePlan(VolumeSlug("enc"), (_MOUNT,))

    def test_unencrypted_drive_is_only_mounted(self) -> None:
        state = MountCapabilities(device_present=True, mounted=False)
        config = _config(_volume("plain", encrypted=False))
        [plan] = _plan(config, {"plain": state}, mounting=True)
        assert plan == VolumePlan(VolumeSlug("plain"), (_MOUNT,))

    def test_already_mounted_needs_nothing(self) -> None:
        [plan] = _plan(_config(_volume("enc")), {"enc": _MOUNTED}, mounting=True)
        assert plan == VolumePlan(
            VolumeSlug("enc"),
            (),
            PlanReason(PlanReasonKind.ALREADY_MOUNTED, mounted_at="/mnt/enc"),
        )

    def test_absent_drive_needs_nothing(self) -> None:
        [plan] = _plan(_config(_volume("enc")), {"enc": _ABSENT}, mounting=True)
        assert plan == VolumePlan(
            VolumeSlug("enc"),
            (),
            PlanReason(PlanReasonKind.DEVICE_NOT_PRESENT),
        )

    def test_absent_image_needs_nothing(self) -> None:
        mount = DiskImageMountConfig(image="/Users/me/docs.dmg", passphrase_id="docs")
        config = _config(LocalVolume(slug="docs", mount=mount))
        [plan] = _plan(config, {"docs": _ABSENT}, mounting=True)
        assert plan == VolumePlan(
            VolumeSlug("docs"),
            (),
            PlanReason(PlanReasonKind.IMAGE_NOT_FOUND),
        )

    def test_detached_image_is_attached_first(self) -> None:
        state = _LOCKED.model_copy(update={"attached": False})
        [plan] = _plan(_config(_volume("enc")), {"enc": state}, mounting=True)
        assert plan == VolumePlan(VolumeSlug("enc"), (_ATTACH, _UNLOCK, _MOUNT))

    def test_image_without_the_configured_uuid_cannot_be_mounted(self) -> None:
        state = _LOCKED.model_copy(
            update={
                "attached": True,
                "mount_failure_reason": MountFailureKind.IMAGE_MISMATCH,
            },
        )
        [plan] = _plan(_config(_volume("enc")), {"enc": state}, mounting=True)
        assert plan == VolumePlan(
            VolumeSlug("enc"),
            (),
            PlanReason(PlanReasonKind.IMAGE_MISMATCH),
        )

    def test_encrypted_volume_without_a_passphrase_id_cannot_be_mounted(self) -> None:
        state = _LOCKED.model_copy(
            update={"mount_failure_reason": MountFailureKind.PASSPHRASE_ID_MISSING},
        )
        config = _config(_volume("enc", encrypted=False))
        [plan] = _plan(config, {"enc": state}, mounting=True)
        reason = PlanReason(PlanReasonKind.PASSPHRASE_ID_MISSING)
        assert plan == VolumePlan(VolumeSlug("enc"), (), reason)


class TestUmountPlan:
    def test_attached_image_is_detached_last(self) -> None:
        state = _MOUNTED.model_copy(update={"attached": True})
        [plan] = _plan(_config(_volume("enc")), {"enc": state}, mounting=False)
        assert plan == VolumePlan(VolumeSlug("enc"), (_UNMOUNT, _LOCK, _DETACH))

    def test_mounted_drive_is_unmounted_then_locked(self) -> None:
        [plan] = _plan(_config(_volume("enc")), {"enc": _MOUNTED}, mounting=False)
        assert plan == VolumePlan(VolumeSlug("enc"), (_UNMOUNT, _LOCK))

    def test_unlocked_but_not_mounted_is_only_locked(self) -> None:
        config = _config(_volume("enc"))
        [plan] = _plan(config, {"enc": _UNLOCKED_ONLY}, mounting=False)
        assert plan == VolumePlan(VolumeSlug("enc"), (_LOCK,))

    def test_unencrypted_mounted_drive_is_only_unmounted(self) -> None:
        state = MountCapabilities(device_present=True, mounted=True)
        config = _config(_volume("plain", encrypted=False))
        [plan] = _plan(config, {"plain": state}, mounting=False)
        assert plan == VolumePlan(VolumeSlug("plain"), (_UNMOUNT,))

    def test_locked_drive_needs_nothing(self) -> None:
        [plan] = _plan(_config(_volume("enc")), {"enc": _LOCKED}, mounting=False)
        assert plan == VolumePlan(
            VolumeSlug("enc"),
            (),
            PlanReason(PlanReasonKind.NOT_MOUNTED),
        )


class TestPlanLifecycle:
    def test_probe_failure_is_reported_not_raised(self) -> None:
        states: dict[str, MountCapabilities | Exception] = {
            "enc": OSError("No route to host"),
        }

        [plan] = _plan(_config(_volume("enc")), states, mounting=True)

        assert plan.probe_failed is True
        assert plan.actions == ()
        assert plan.reason == PlanReason(
            PlanReasonKind.UNREACHABLE,
            error="No route to host",
        )

    def test_unknown_mount_state_is_a_probe_failure_when_unmounting(self) -> None:
        state = MountCapabilities(device_present=True)

        [plan] = _plan(_config(_volume("enc")), {"enc": state}, mounting=False)

        assert plan == VolumePlan(
            VolumeSlug("enc"),
            (),
            PlanReason(PlanReasonKind.STATE_UNKNOWN),
        )

    def test_unknown_lock_state_is_a_probe_failure_when_mounting(self) -> None:
        state = MountCapabilities(device_present=True, mounted=False)

        [plan] = _plan(_config(_volume("enc")), {"enc": state}, mounting=True)

        assert plan == VolumePlan(
            VolumeSlug("enc"),
            (),
            PlanReason(PlanReasonKind.STATE_UNKNOWN),
        )

    def test_missing_local_tool_is_reported_as_not_installed(self) -> None:
        states: dict[str, MountCapabilities | Exception] = {
            "enc": FileNotFoundError(2, "No such file or directory", "lsblk"),
        }

        [plan] = _plan(_config(_volume("enc")), states, mounting=False)

        assert plan == VolumePlan(
            VolumeSlug("enc"),
            (),
            PlanReason(PlanReasonKind.TOOL_NOT_INSTALLED, tool="lsblk"),
        )

    def test_umount_is_planned_in_reverse_order(self) -> None:
        config = _config(_volume("first"), _volume("second"))
        states: dict[str, MountCapabilities | Exception] = {
            "first": _MOUNTED,
            "second": _MOUNTED,
        }

        mounting = _plan(config, states, mounting=True)
        umounting = _plan(config, states, mounting=False)

        assert [p.volume_slug for p in mounting] == ["first", "second"]
        assert [p.volume_slug for p in umounting] == ["second", "first"]

    def test_names_filter_selects_volumes(self) -> None:
        config = _config(_volume("first"), _volume("second"))
        # Probing an unselected volume would raise KeyError.
        states: dict[str, MountCapabilities | Exception] = {"second": _LOCKED}

        plans = _plan(config, states, mounting=True, names=[VolumeSlug("second")])

        assert [p.volume_slug for p in plans] == ["second"]

    def test_volumes_without_mount_config_are_ignored(self) -> None:
        config = Config(
            volumes={
                "enc": _volume("enc"),
                "fixed": LocalVolume(slug="fixed", path="/srv/data"),
            },
        )

        plans = _plan(config, {"enc": _LOCKED}, mounting=True)

        assert [p.volume_slug for p in plans] == ["enc"]


class TestSharedImage:
    """Two volumes in the same disk image."""

    def _config(self) -> Config:
        def volume(slug: str, number: int) -> LocalVolume:
            mount = UdisksMountConfig(
                device_uuid=f"00000000-0000-0000-0000-00000000000{number}",
                image="/srv/docs.img",
            )
            return LocalVolume(slug=slug, mount=mount)

        return _config(volume("one", 1), volume("two", 2))

    def _on_mac(self) -> Config:
        return _config(
            *(
                LocalVolume(
                    slug=slug,
                    mount=DiskImageMountConfig(
                        image="/srv/docs.img",
                        passphrase_id="docs",
                        volume_uuid=f"00000000-0000-0000-0000-00000000000{number}",
                    ),
                )
                for number, slug in enumerate(("one", "two"))
            ),
        )

    def _mounted(self, slug: str, *, attached: bool | None) -> MountCapabilities:
        return MountCapabilities(
            device_present=True,
            attached=attached,
            unlocked=True if attached is None else None,
            mounted=True,
            effective_path=f"/mnt/{slug}",
            image_mountpoints=("/mnt/one", "/mnt/two"),
        )

    def test_is_attached_once(self) -> None:
        state = MountCapabilities(device_present=True, attached=False, mounted=False)
        plans = _plan(self._config(), {"one": state, "two": state}, mounting=True)
        assert [p.actions for p in plans] == [(_ATTACH, _MOUNT), (_MOUNT,)]

    def test_an_encrypted_one_on_macos_is_unlocked_once(self) -> None:
        states = {"one": _LOCKED, "two": _LOCKED}
        plans = _plan(self._on_mac(), dict(states), mounting=True)
        assert [p.actions for p in plans] == [(_UNLOCK, _MOUNT), (_MOUNT,)]

    def test_an_encrypted_one_on_macos_is_locked_with_the_last_volume(self) -> None:
        states = {s: self._mounted(s, attached=None) for s in ("one", "two")}
        plans = _plan(self._on_mac(), dict(states), mounting=False)
        assert [p.actions for p in plans] == [(_UNMOUNT,), (_UNMOUNT, _LOCK)]

    def test_is_detached_with_the_last_volume(self) -> None:
        states = {s: self._mounted(s, attached=True) for s in ("one", "two")}
        plans = _plan(self._config(), dict(states), mounting=False)
        assert [p.actions for p in plans] == [(_UNMOUNT,), (_UNMOUNT, _DETACH)]

    def test_stays_attached_for_a_volume_left_mounted(self) -> None:
        states = {s: self._mounted(s, attached=True) for s in ("one", "two")}
        [plan] = _plan(
            self._config(),
            dict(states),
            mounting=False,
            names=[VolumeSlug("one")],
        )
        assert plan.actions == (_UNMOUNT,)


class TestSharedContainer:
    """Two logical volumes in the same LUKS container, of a drive."""

    def _config(self) -> Config:
        return _config(
            *(
                LocalVolume(
                    slug=slug,
                    mount=UdisksMountConfig(
                        device_uuid="00000000-0000-0000-0000-000000000001",
                        encryption=LuksEncryptionConfig(passphrase_id="lvm"),
                        logical_volume=f"backups/{slug}",
                    ),
                )
                for slug in ("one", "two")
            ),
        )

    def _mounted(self, slug: str) -> MountCapabilities:
        return _MOUNTED.model_copy(
            update={
                "effective_path": f"/mnt/{slug}",
                "container_mountpoints": ("/mnt/one", "/mnt/two"),
            },
        )

    def test_is_unlocked_once(self) -> None:
        plans = _plan(self._config(), {"one": _LOCKED, "two": _LOCKED}, mounting=True)
        assert [p.actions for p in plans] == [(_UNLOCK, _MOUNT), (_MOUNT,)]

    def test_is_locked_with_the_last_volume(self) -> None:
        states = {slug: self._mounted(slug) for slug in ("one", "two")}
        plans = _plan(self._config(), dict(states), mounting=False)
        assert [p.actions for p in plans] == [(_UNMOUNT,), (_UNMOUNT, _LOCK)]

    def test_stays_unlocked_for_a_volume_left_mounted(self) -> None:
        states = {slug: self._mounted(slug) for slug in ("one", "two")}
        [plan] = _plan(
            self._config(),
            dict(states),
            mounting=False,
            names=[VolumeSlug("one")],
        )
        assert plan.actions == (_UNMOUNT,)


def _in_bundle(slug: str, **keys: object) -> LocalVolume:
    mount = DiskImageMountConfig.model_validate(
        {"image": "/Users/me/i.sparsebundle", "passphrase-id": "i", **keys},
    )
    return LocalVolume(slug=slug, path=f"/Volumes/{slug}", mount=mount)


def test_a_sparse_bundle_is_compacted_before_it_is_first_attached() -> None:
    uuids = [f"1653E897-6197-4423-BF49-60F2D8C94A7{n}" for n in range(2)]
    config = _config(
        *(
            _in_bundle(slug, **{"volume-uuid": uuid})
            for slug, uuid in zip(("one", "two"), uuids, strict=True)
        ),
    )

    plans = _plan(config, {"one": _LOCKED, "two": _LOCKED}, mounting=True)

    assert [p.actions for p in plans] == [(_COMPACT, _UNLOCK, _MOUNT), (_MOUNT,)]


def test_a_sparse_bundle_that_is_attached_or_not_to_be_compacted() -> None:
    config = _config(_in_bundle("one"))
    kept = _config(_in_bundle("one", compact=False))

    [attached] = _plan(config, {"one": _UNLOCKED_ONLY}, mounting=True)
    [turned_off] = _plan(kept, {"one": _LOCKED}, mounting=True)

    assert attached.actions == (_MOUNT,)
    assert turned_off.actions == (_UNLOCK, _MOUNT)
