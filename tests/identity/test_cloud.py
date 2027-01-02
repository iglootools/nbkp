"""What `lock` and the checks before a run do about cloud folders."""

import json
from typing import Any
from uuid import UUID, uuid4

import pytest
from typer.testing import Result

from nbkp.config import (
    CloudFolder,
    RcloneService,
    RcloneSyncConfig,
    ServiceSlug,
    SyncSlug,
)
from tests.fakes import FakeCommandRunner, completed
from tests.identity.fake_cloud import FakeCloud
from tests.identity.places import PlacesSetup, run_with
from tests.preflight.fake_hosts import healthy_host
from tests.rclone_config import FOLDER_ID, sentinel_of

_MEDIA = CloudFolder(ServiceSlug("cloud"), "media")
_OLD = CloudFolder(ServiceSlug("cloud"), "old")


@pytest.fixture
def cloud(setup: PlacesSetup) -> FakeCloud:
    """Copy ``docs`` to a cloud folder, and another one to ``photos-copy``."""
    setup.init_all()
    _with_syncs(
        setup,
        RcloneSyncConfig(slug="docs", source="docs", destination="cloud", path="media"),
        RcloneSyncConfig(
            slug="photos",
            source="cloud",
            destination="photos-copy",
            path="old",
        ),
    )
    host = healthy_host(
        FakeCommandRunner().on(
            *("rclone", "--version"),
            returns=completed(stdout="rclone v1.70.0\n"),
        ),
    )
    cloud = FakeCloud({"old": {"a.jpg": ""}}, others=run_with(host))
    setup.run = cloud
    assert setup.init("--all").exit_code == 0
    return cloud


def _with_syncs(setup: PlacesSetup, *syncs: RcloneSyncConfig) -> None:
    service = RcloneService(slug="cloud", type="rclone", remote="cloud")
    setup.config = setup.config.model_copy(
        update={
            "services": {service.slug: service},
            "syncs": {sync.slug: sync for sync in syncs},
        },
    )


def _change(setup: PlacesSetup, slug: str, **fields: object) -> None:
    changed = setup.config.syncs[SyncSlug(slug)].model_copy(update=fields)
    setup.config = setup.config.model_copy(
        update={"syncs": {**setup.config.syncs, changed.slug: changed}},
    )


def _errors(setup: PlacesSetup) -> dict[str, list[str]]:
    shown = setup.invoke("preflight check", "-o", "json")
    syncs: list[dict[str, Any]] = json.loads(shown.stdout)["syncs"]
    return {s["slug"]: s["errors"] for s in syncs if s["errors"]}


def _locked(setup: PlacesSetup) -> Result:
    result = setup.record()
    assert result.exit_code == 0, result.output
    return result


def test_the_lock_has_each_folder_and_what_it_is_a_copy_of(
    setup: PlacesSetup,
    cloud: FakeCloud,
) -> None:
    assert _errors(setup) == {}

    shown = _locked(setup)

    assert "docs: cloud:media: new" in shown.output
    lock = setup.lock
    media, old = lock.cloud_folders[_MEDIA], lock.cloud_folders[_OLD]
    assert media.id == cloud.id_of("media")
    assert media.sources == (setup.endpoint_id("docs"),)
    # One to copy from is a source like any other.
    assert old.id == cloud.id_of("old", ".nbkp-src")
    copy = lock.sync_endpoints[setup.endpoint("photos-copy").slug]
    assert copy.sources == (old.id,)
    assert "as the lock has it" in _locked(setup).output
    assert _errors(setup) == {}


@pytest.mark.parametrize(
    ("sentinel_path", "sync"),
    [("media/.nbkp-dst", "docs"), ("old/.nbkp-src", "photos")],
)
@pytest.mark.parametrize("says", [None, "", "?", sentinel_of()])
def test_another_folder_stops_its_sync_until_it_is_accepted(
    setup: PlacesSetup,
    cloud: FakeCloud,
    sentinel_path: str,
    sync: str,
    says: str | None,
) -> None:
    """Without the id, a wrong path would empty a copy, or fill another folder."""
    _locked(setup)
    before = setup.lock
    folder, _, name = sentinel_path.partition("/")
    cloud.folders[folder] = {} if says is None else {name: says}

    assert _errors(setup) == {sync: ["service-id-conflict"]}
    assert setup.record().exit_code == 1
    assert setup.lock == before

    accepted = setup.record("--sync", sync)

    assert (accepted.exit_code == 0) is (says == sentinel_of())
    ids = {f.path: place.id for f, place in setup.lock.cloud_folders.items()}
    assert (ids[folder] == FOLDER_ID) is (says == sentinel_of())


def test_another_source_stops_its_sync_until_it_is_accepted(
    setup: PlacesSetup,
    cloud: FakeCloud,
) -> None:
    del cloud
    _locked(setup)
    _change(setup, "docs", source="photos")

    assert _errors(setup) == {"docs": ["service-source-conflict"]}
    refused = setup.record()
    assert refused.exit_code == 1
    assert "cloud:media is a copy of docs, and docs would" in refused.output

    assert setup.record("--sync", "docs").exit_code == 0
    sources = setup.lock.cloud_folders[_MEDIA].sources
    assert sources == (setup.endpoint_id("photos"),)


def test_one_more_sync_that_can_share_a_folder_is_added(
    setup: PlacesSetup,
    cloud: FakeCloud,
) -> None:
    del cloud
    _locked(setup)
    _with_syncs(
        setup,
        *(
            RcloneSyncConfig(
                slug=slug,
                source=slug,
                destination="cloud",
                path="media",
                filters=filters,
            )
            for slug, filters in (
                ("docs", ["- /photos/**"]),
                ("photos", ["+ /photos/**", "- **"]),
            )
        ),
    )
    _change(setup, "docs", options=["--ignore-case"])
    _change(setup, "photos", options=["--ignore-case"])
    assert setup.record("--prune").exit_code == 0

    _locked(setup)

    sources = setup.lock.cloud_folders[_MEDIA].sources
    assert {*sources} == {setup.endpoint_id(s) for s in ("docs", "photos")}


def test_two_syncs_that_cannot_share_a_folder_are_a_mistake(
    setup: PlacesSetup,
    cloud: FakeCloud,
) -> None:
    del cloud
    _locked(setup)
    _with_syncs(
        setup,
        *(
            RcloneSyncConfig(slug=s, source=s, destination="cloud", path="media")
            for s in ("docs", "photos")
        ),
    )
    setup.record("--prune")
    before = setup.lock.services

    assert _errors(setup) == {
        slug: ["service-shared-unsafely"] for slug in ("docs", "photos")
    }
    assert setup.record("--sync", "docs", "--sync", "photos").exit_code == 1
    assert setup.lock.services == before


def test_a_folder_with_another_id_for_each_direction_is_not_recorded(
    setup: PlacesSetup,
    cloud: FakeCloud,
) -> None:
    """One of the sentinels came from elsewhere, and nothing says which one."""
    _change(setup, "photos", path="media")
    cloud.folders["media"][".nbkp-src"] = sentinel_of()

    shown = setup.record()

    assert shown.exit_code == 1
    assert "has one id in .nbkp-src and another one in .nbkp-dst" in shown.output
    assert _MEDIA not in setup.lock.cloud_folders
    assert _errors(setup) == {
        "docs": ["service-id-conflict"],
        "photos": ["service-id-conflict"],
    }


def test_a_folder_that_no_sync_has_any_more_is_pruned(
    setup: PlacesSetup,
    cloud: FakeCloud,
) -> None:
    del cloud
    _locked(setup)
    _change(setup, "docs", path="elsewhere")

    left = setup.invoke("run")
    assert left.exit_code == 1
    assert "cloud folders cloud:media" in " ".join(left.output.split())

    assert setup.record("--prune").exit_code == 0
    assert _OLD in setup.lock.cloud_folders
    assert _MEDIA not in setup.lock.cloud_folders


def test_a_service_that_does_not_answer_keeps_what_the_lock_has(
    setup: PlacesSetup,
    cloud: FakeCloud,
) -> None:
    _locked(setup)
    before = setup.lock
    cloud.offline = True

    shown = _locked(setup)

    assert "docs: skipped: its service" in shown.output
    assert setup.lock == before


def test_two_remotes_of_one_folder_are_one_place(
    setup: PlacesSetup,
    cloud: FakeCloud,
) -> None:
    """As with an encrypted remote, and another one for what is beside its files."""
    _locked(setup)
    found: UUID | None = cloud.id_of("media")
    assert found is not None
    cloud.folders["same"] = {".nbkp-dst": sentinel_of(found)}
    _with_syncs(
        setup,
        *(
            RcloneSyncConfig(slug=slug, source=slug, destination="cloud", path=path)
            for slug, path in (("docs", "media"), ("photos", "same"))
        ),
    )
    setup.record("--prune")

    # Both, as nothing says whose files these are.
    assert _errors(setup) == {
        slug: ["service-shared-unsafely"] for slug in ("docs", "photos")
    }

    _change(setup, "docs", unsafe_share_folder_with=["photos"])
    assert _errors(setup) == {}
    cloud.folders["same"] = {".nbkp-dst": sentinel_of(uuid4())}
    assert _errors(setup) == {}
