"""Tests for the in-place snapshots in the config: where they apply, and go."""

from typing import Any

import pydantic
import pytest

from nbkp.config import (
    Config,
    ConfigValidationErrorKind,
    InPlaceSnapshotsEndpoint,
    InPlaceSnapshotSyncConfig,
    RetentionConfig,
    SnapshotsConfig,
    SyncEndpointSlug,
    SyncSlug,
)
from nbkp.config.output import format_validation_problem
from nbkp.ordering.graph import sort_syncs

_REFLINK = {"engine": "reflink", "retention_rules": {"last": 10}}


def _raw(
    settings: object = _REFLINK,
    *,
    photos: dict[str, Any] | None = None,
    **more: dict[str, Any],
) -> dict[str, Any]:
    """Return a raw config that copies ``photos`` to a second drive, and that on."""
    return {
        "volumes": {
            "drive": {
                "type": "local",
                "path": "/drive",
                **({"in-place-snapshots": settings} if settings is not None else {}),
            },
            "backup": {"type": "local", "path": "/backup"},
            "offsite": {"type": "local", "path": "/offsite"},
        },
        "sync-endpoints": {
            "photos": {"volume": "drive", "subdir": "media/photos", **(photos or {})},
            "copy": {"volume": "backup", "subdir": "photos"},
            "far-copy": {"volume": "offsite"},
            **more.get("endpoints", {}),
        },
        "syncs": {
            "near": {"source": "photos", "destination": "copy"},
            "far": {"source": "copy", "destination": "far-copy"},
            **more.get("syncs", {}),
        },
    }


def _derived(raw: dict[str, Any]) -> Config:
    return Config.model_validate(raw).with_in_place_snapshots()


def _snapshots(config: Config) -> dict[str, str | None]:
    """Return where the snapshots of each source are."""
    return {
        str(sync.source): config.sync_endpoints[sync.destination].subdir
        for sync in config.syncs.values()
        if isinstance(sync, InPlaceSnapshotSyncConfig)
    }


def test_a_source_gets_a_sync_that_takes_its_snapshots() -> None:
    config = _derived(_raw())
    assert config.syncs[SyncSlug("snapshot-photos")] == InPlaceSnapshotSyncConfig(
        slug="snapshot-photos",
        source="photos",
        destination="photos-in-place-snapshots",
    )
    slug = SyncEndpointSlug("photos-in-place-snapshots")
    assert config.sync_endpoints[slug] == InPlaceSnapshotsEndpoint(
        slug=slug,
        volume="drive",
        subdir=".nbkp-snapshots/media/photos",
        snapshots=SnapshotsConfig(
            engine="reflink",
            retention_rules=RetentionConfig(last=10),
        ),
        captures="media/photos",
    )
    assert config.syncs[SyncSlug("near")].source == slug


def test_a_folder_that_a_sync_writes_has_them_taken_before_it_is_read_again() -> None:
    raw = _raw(None)
    raw["volumes"]["backup"]["in-place-snapshots"] = _REFLINK
    config = _derived(raw)
    assert list(_snapshots(config)) == ["copy"]
    assert list(sort_syncs(config, config.syncs)) == ["near", "snapshot-copy", "far"]
    assert config.syncs[SyncSlug("near")].destination == "copy"
    assert config.syncs[SyncSlug("far")].source == "copy-in-place-snapshots"


def test_a_folder_at_the_end_of_the_chain_can_have_them() -> None:
    raw = _raw(None)
    raw["volumes"]["offsite"]["in-place-snapshots"] = _REFLINK
    assert _snapshots(_derived(raw)) == {"far-copy": ".nbkp-snapshots"}


def test_a_folder_that_no_sync_uses_can_have_them() -> None:
    raw = _raw()
    raw["syncs"] = {}
    raw["sync-endpoints"] = {"photos": raw["sync-endpoints"]["photos"]}
    config = _derived(raw)
    assert config.syncs[SyncSlug("snapshot-photos")].enabled


def test_a_folder_that_has_snapshots_gets_none() -> None:
    raw = _raw()
    raw["volumes"]["backup"]["in-place-snapshots"] = _REFLINK
    raw["sync-endpoints"]["copy"]["snapshots"] = {"engine": "reflink"}
    assert list(_snapshots(_derived(raw))) == ["photos"]


@pytest.mark.parametrize(
    ("selected", "expected"),
    [
        # What nothing writes is captured as it is now.
        ("near", ["snapshot-photos", "snapshot-copy", "near"]),
        # What a sync left out writes may be half written: its last snapshot is not.
        ("far", ["far"]),
    ],
)
def test_a_selected_sync_brings_the_snapshots_that_go_with_it(
    selected: str,
    expected: list[str],
) -> None:
    raw = _raw()
    raw["volumes"]["backup"]["in-place-snapshots"] = _REFLINK
    assert _derived(raw).with_in_place_snapshots_of([SyncSlug(selected)]) == expected


def test_deriving_twice_changes_nothing() -> None:
    config = _derived(_raw())
    assert config.with_in_place_snapshots() == config


def test_without_the_setting_nothing_is_derived() -> None:
    config = Config.model_validate(_raw(None))
    assert config.with_in_place_snapshots() == config


@pytest.mark.parametrize("enabled", [True, False])
def test_a_snapshot_is_only_taken_for_a_sync_that_runs(*, enabled: bool) -> None:
    raw = _raw()
    raw["syncs"]["near"]["enabled"] = enabled
    assert _derived(raw).syncs[SyncSlug("snapshot-photos")].enabled is enabled


_DUMP = {
    "type": "database",
    "source": "photos",
    "databases": ["library.db"],
    "destination": "dumps",
}


def test_a_database_is_dumped_from_the_original() -> None:
    raw = _raw()
    raw["sync-endpoints"]["dumps"] = {"volume": "backup", "subdir": "dumps"}
    raw["syncs"]["dump"] = _DUMP
    config = _derived(raw)
    assert config.syncs[SyncSlug("dump")].source == "photos"
    assert config.syncs[SyncSlug("near")].source == "photos-in-place-snapshots"


def test_what_only_a_database_sync_reads_gets_them_when_asked_for() -> None:
    raw = _raw()
    raw["syncs"]["near"] = {**_DUMP, "destination": "copy"}
    assert not _snapshots(_derived(raw))
    raw["sync-endpoints"]["photos"]["in-place-snapshots"] = _REFLINK
    assert list(_snapshots(_derived(raw))) == ["photos"]


def test_an_endpoint_can_opt_out() -> None:
    config = _derived(_raw(photos={"in-place-snapshots": False}))
    assert not _snapshots(config)


@pytest.mark.parametrize("volume_settings", [None, {**_REFLINK, "directory": "old"}])
def test_an_endpoint_can_have_its_own_engine(
    volume_settings: dict[str, Any] | None,
) -> None:
    own = {"engine": "btrfs", "retention_rules": {"last": 3}}
    config = _derived(_raw(volume_settings, photos={"in-place-snapshots": own}))
    [endpoint] = [
        e for e in config.sync_endpoints.values() if "in-place-snapshots" in e.slug
    ]
    assert endpoint.snapshots == SnapshotsConfig(
        engine="btrfs",
        retention_rules=RetentionConfig(last=3),
    )
    # The directory is the volume's, so that all its snapshots are in one place.
    directory = "old" if volume_settings is not None else ".nbkp-snapshots"
    assert endpoint.subdir == f"{directory}/media/photos"


def test_a_whole_volume_keeps_its_snapshots_at_the_top_of_the_directory() -> None:
    raw = _raw()
    raw["sync-endpoints"]["photos"] = {"volume": "drive"}
    assert _snapshots(_derived(raw)) == {"photos": ".nbkp-snapshots"}


def test_a_long_slug_is_no_problem() -> None:
    raw = _raw()
    slug = "p" * 50
    raw["sync-endpoints"][slug] = raw["sync-endpoints"].pop("photos")
    raw["syncs"]["near"]["source"] = slug
    assert list(_snapshots(_derived(raw))) == [slug]


def _problem(raw: dict[str, Any]) -> tuple[str, str]:
    """Return the kind and the message of the only validation error of *raw*."""
    with pytest.raises(pydantic.ValidationError) as caught:
        Config.model_validate(raw)
    [error] = caught.value.errors()
    kind = ConfigValidationErrorKind(error["type"])
    return kind, format_validation_problem(kind, error.get("ctx", {}))


def test_a_whole_volume_needs_a_directory_that_syncs_leave_out() -> None:
    raw = _raw({**_REFLINK, "directory": "backups"})
    raw["sync-endpoints"]["photos"] = {"volume": "drive"}
    kind, message = _problem(raw)
    assert kind == ConfigValidationErrorKind.IN_PLACE_SNAPSHOTS_NOT_HIDDEN
    assert "starts with '.nbkp-'" in message


@pytest.mark.parametrize(
    ("directory", "other"),
    [
        # Where the snapshots go, above it, and below it.
        ("backups", "backups/media/photos"),
        ("backups", "backups/media"),
        ("backups", "backups/media/photos/raw"),
        ("media/photos", None),
    ],
)
def test_snapshots_cannot_go_where_a_sync_endpoint_is(
    directory: str,
    other: str | None,
) -> None:
    raw = _raw({**_REFLINK, "directory": directory})
    if other is not None:
        raw["sync-endpoints"]["other"] = {"volume": "drive", "subdir": other}
    kind, message = _problem(raw)
    assert kind == ConfigValidationErrorKind.IN_PLACE_SNAPSHOTS_OVERLAP
    assert f"'{directory}/media/photos'" in message


def test_snapshots_can_be_beside_other_backups() -> None:
    raw = _raw({**_REFLINK, "directory": "backups"})
    raw["sync-endpoints"]["other"] = {"volume": "drive", "subdir": "backups/github"}
    assert _snapshots(_derived(raw))["photos"] == "backups/media/photos"


def test_an_endpoint_has_one_kind_of_snapshots() -> None:
    raw = _raw(
        photos={"in-place-snapshots": _REFLINK, "snapshots": {"engine": "reflink"}},
    )
    kind, message = _problem(raw)
    assert kind == ConfigValidationErrorKind.TWO_KINDS_OF_SNAPSHOTS
    assert "has both 'snapshots' and 'in-place-snapshots'" in message


@pytest.mark.parametrize(
    "more",
    [
        {"syncs": {"snapshot-photos": {"source": "photos", "destination": "x"}}},
        {"endpoints": {"photos-in-place-snapshots": {"volume": "offsite"}}},
        {"services": {"photos-in-place-snapshots": {"type": "github"}}},
    ],
)
def test_a_name_nbkp_gives_is_taken(more: dict[str, Any]) -> None:
    raw = _raw()
    raw["sync-endpoints"] |= {"x": {"volume": "backup", "subdir": "x"}}
    raw["sync-endpoints"]["far-copy"]["subdir"] = "copy"
    raw["sync-endpoints"] |= {
        slug: {**endpoint, "subdir": "y"}
        for slug, endpoint in more.get("endpoints", {}).items()
    }
    raw["syncs"] |= more.get("syncs", {})
    raw["services"] = more.get("services", {})
    assert _problem(raw)[0] == ConfigValidationErrorKind.IN_PLACE_SNAPSHOTS_SLUG_TAKEN


def test_the_derived_type_is_not_for_config_files() -> None:
    raw = _raw(None)
    raw["syncs"]["near"]["type"] = "in-place-snapshot"
    kind, message = _problem(raw)
    assert kind == ConfigValidationErrorKind.DERIVED_SYNC_TYPE
    assert "set 'in-place-snapshots' on the volume instead" in message


@pytest.mark.parametrize(
    "settings",
    [
        # An edit in place would change the snapshot too.
        {"engine": "hard-link"},
        {**_REFLINK, "directory": "."},
        {**_REFLINK, "directory": "../elsewhere"},
        {**_REFLINK, "retention_rules": {"last": 0}},
    ],
)
def test_unusable_settings_are_refused(settings: dict[str, Any]) -> None:
    with pytest.raises(pydantic.ValidationError):
        Config.model_validate(_raw(settings))


def test_taking_only_some_snapshots_still_mounts_the_drive_of_an_image() -> None:
    mount = {"engine": "udisks", "device-uuid": "5941f273-f73c-44c5-a3ef-fae7248db1b6"}
    raw = _raw()
    raw["volumes"]["drive"]["mount"] = {**mount, "image": "/usb/drive.img"}
    raw["volumes"]["usb"] = {"type": "local", "path": "/usb", "mount": mount}
    config = _derived(raw).only_in_place_snapshots([SyncEndpointSlug("photos")])
    assert set(config.volumes) == {"usb", "drive"}
