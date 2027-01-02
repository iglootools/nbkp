"""Tests for which syncs may write to the same folder on a service."""

import pytest
from pydantic import ValidationError

from nbkp.config import (
    Config,
    LocalVolume,
    RcloneService,
    RcloneSyncConfig,
    SyncEndpoint,
)
from nbkp.syncengine.rclone.sharing import (
    Sharing,
    SharingKind,
    can_share,
    compare_syncs,
    declared_overlaps,
)


def _export(slug: str, *filters: str, **fields: object) -> RcloneSyncConfig:
    return RcloneSyncConfig.model_validate(
        {
            "slug": slug,
            "source": "photos",
            "destination": "cloud",
            "path": "",
            "filters": filters,
            **fields,
        },
    )


_ONLY_JPG = _export("a", "+ /jpg/**", "- **", options=["--ignore-case"])
_NO_JPG = _export("b", "- /jpg/**", options=["--ignore-case=true"])
_ALL = _export("b")


def _config(*syncs: RcloneSyncConfig) -> Config:
    return Config(
        volumes={"v": LocalVolume(slug="v", path="/v")},
        services={"cloud": RcloneService(slug="cloud", type="rclone", remote="cloud")},
        sync_endpoints={
            "photos": SyncEndpoint(slug="photos", volume="v", subdir="photos"),
            "restored": SyncEndpoint(slug="restored", volume="v", subdir="restored"),
        },
        syncs={sync.slug: sync for sync in syncs},
    )


@pytest.mark.parametrize(
    ("first", "second", "sharing"),
    [
        (_ONLY_JPG, _NO_JPG, Sharing(SharingKind.SEPARATE)),
        (_ONLY_JPG, _ALL, Sharing(SharingKind.OVERLAPPING, "jpg/a")),
        (
            _export("a", "+ /x/**", "- **"),
            _export("b", "- /x/**"),
            Sharing(SharingKind.OVERLAPPING, "x/a", "X/a"),
        ),
        (
            _ONLY_JPG,
            _export("b", "- {{.*}}"),
            Sharing(SharingKind.UNREADABLE, "- {{.*}}"),
        ),
        (
            _ONLY_JPG,
            _export("b", "- /jpg/**", options=["--suffix=.jpg"]),
            Sharing(SharingKind.UNREADABLE, "--suffix=.jpg"),
        ),
    ],
)
def test_only_what_is_proven_is_called_separate(
    first: RcloneSyncConfig,
    second: RcloneSyncConfig,
    sharing: Sharing,
) -> None:
    config = _config(first, second)
    assert compare_syncs(first, second, config) == sharing
    assert can_share(first, second, config) is (sharing.kind is SharingKind.SEPARATE)


def test_the_files_of_nbkp_and_of_the_system_are_of_no_sync() -> None:
    only = _export("a", "+ .nbkp-dst", "+ .DS_Store", "- *")
    assert can_share(only, _ALL, _config(only, _ALL))


@pytest.mark.parametrize("declares", ["a", "b"])
def test_either_sync_can_declare_what_is_not_proven(declares: str) -> None:
    syncs = [
        _export(slug, unsafe_share_folder_with=[other] if slug == declares else [])
        for slug, other in (("a", "b"), ("b", "a"))
    ]
    config = _config(*syncs)

    assert can_share(syncs[0], syncs[1], config)
    assert declared_overlaps(syncs[0], config) == (
        ("b", Sharing(SharingKind.OVERLAPPING, "a")),
    )


def test_a_declaration_is_for_the_syncs_it_names_only() -> None:
    sync, other = _export("a", unsafe_share_folder_with=["b"]), _export("c")
    config = _config(sync, _ALL, other)

    assert can_share(sync, _ALL, config)
    assert not can_share(sync, other, config)


@pytest.mark.parametrize("other", ["a", "elsewhere", "import"])
def test_a_declaration_names_exports_of_the_config(other: str) -> None:
    """One that names anything else would do nothing, and not say it."""
    sync = _export("a", unsafe_share_folder_with=[other])
    restoring = _export("import", source="cloud", destination="restored")
    with pytest.raises(ValidationError, match="rclone_shares_no_folder"):
        _config(sync, restoring)
