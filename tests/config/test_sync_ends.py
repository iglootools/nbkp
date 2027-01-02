"""Tests for the two ends of a sync: each is a sync endpoint or a service."""

from typing import Any

import pydantic
import pytest

from nbkp.config import (
    Config,
    ConfigValidationErrorKind,
    ServiceSlug,
    SyncEndpointSlug,
    SyncSlug,
)
from nbkp.config.output import format_validation_problem

_K = ConfigValidationErrorKind


def _raw(**syncs: dict[str, Any]) -> dict[str, Any]:
    return {
        "volumes": {"drive": {"type": "local", "path": "/drive"}},
        "services": {
            "cloud": {"type": "rclone", "remote": "b2"},
            "hub": {"type": "github", "credential-id": "t"},
            "history": {
                "type": "restic",
                "repository": "sftp:nas:/srv/history",
                "credential-id": "p",
            },
        },
        "sync-endpoints": {
            slug: {"volume": "drive", "subdir": slug}
            for slug in ("docs", "copy", "mirrors")
        },
        "syncs": syncs,
    }


def _problems(raw: dict[str, Any]) -> list[tuple[str, str]]:
    with pytest.raises(pydantic.ValidationError) as caught:
        Config.model_validate(raw)
    return [
        (kind, format_validation_problem(kind, error.get("ctx", {})))
        for error in caught.value.errors()
        for kind in [ConfigValidationErrorKind(error["type"])]
    ]


_COPY = {"source": "docs", "destination": "copy"}
_UPLOAD = {"type": "rclone", "source": "copy", "destination": "cloud", "path": "a"}
_DOWNLOAD = {**_UPLOAD, "source": "cloud", "destination": "mirrors", "path": "b"}


def test_each_end_is_looked_up_among_the_endpoints_and_the_services() -> None:
    config = Config.model_validate(_raw(up=_UPLOAD, down=_DOWNLOAD))
    up, down = (config.syncs[SyncSlug(slug)] for slug in ("up", "down"))

    assert (config.source_slug(up), config.destination_slug(up)) == ("copy", None)
    assert (config.source_slug(down), config.destination_slug(down)) == (
        None,
        "mirrors",
    )
    assert config.service_slug(up) == config.service_slug(down) == "cloud"
    assert [ep.slug for ep in config.endpoints_of(up)] == ["copy"]


def test_a_service_and_a_sync_endpoint_cannot_share_a_name() -> None:
    raw = _raw(copy=_COPY)
    raw["services"]["docs"] = {"type": "rclone", "remote": "b2"}
    assert (
        _K.SHARED_SLUG,
        (
            "'docs' is the name of a service and of a sync endpoint. A sync could mean"
            " either: rename one"
        ),
    ) in _problems(raw)


def test_a_volume_can_have_the_name_of_either() -> None:
    raw = _raw(up=_UPLOAD)
    raw["volumes"] |= {
        slug: {"type": "local", "path": f"/{slug}"} for slug in ("cloud", "docs")
    }
    Config.model_validate(raw)


@pytest.mark.parametrize(
    ("sync", "end"),
    [
        ({"source": "cloud", "destination": "copy"}, "source"),
        ({"source": "docs", "destination": "cloud"}, "destination"),
        ({"type": "git", "source": "hub", "destination": "mirrors"}, "source"),
        ({"type": "command", "source": "cloud", "command": ["x"]}, "source"),
        ({"type": "forge", "source": "hub", "destination": "cloud"}, "destination"),
        ({"type": "restic", "source": "cloud", "destination": "history"}, "source"),
    ],
)
def test_a_service_is_only_where_the_type_takes_one(
    sync: dict[str, Any],
    end: str,
) -> None:
    [(kind, message)] = _problems(_raw(s=sync))
    assert kind == _K.SERVICE_AT_WRONG_END
    assert f"'{sync[end]}' as its {end}," in message


@pytest.mark.parametrize(
    ("sync", "needed"),
    [
        (
            {"type": "restic", "source": "docs", "destination": "copy"},
            "its destination has to be a service of type 'restic'",
        ),
        (
            {"type": "forge", "source": "docs", "destination": "mirrors"},
            "its source has to be a service of type 'github' or",
        ),
    ],
)
def test_a_sync_endpoint_is_not_where_the_type_needs_a_service(
    sync: dict[str, Any],
    needed: str,
) -> None:
    [(kind, message)] = _problems(_raw(s=sync))
    assert kind == _K.SYNC_WITHOUT_SERVICE
    assert needed in message


def test_many_syncs_can_write_to_a_service() -> None:
    Config.model_validate(
        _raw(
            a={"type": "restic", "source": "docs", "destination": "history"},
            b={"type": "restic", "source": "copy", "destination": "history"},
        ),
    )


def test_other_folders_of_a_service_order_nothing() -> None:
    config = Config.model_validate(
        _raw(copy=_COPY, up=_UPLOAD, down={**_DOWNLOAD, "destination": "docs"}),
    )
    assert config.sync_predecessors(config.syncs) == {
        "copy": {"down"},
        "up": {"copy"},
        "down": set(),
    }


@pytest.mark.parametrize(
    ("written", "read", "is_after"),
    [
        ("a", "a", True),
        ("a", "a/", True),
        ("a", "a/b", True),
        ("a/b", "a", True),
        ("a/b", "", True),
        ("a", "ab", False),
        # From the home folder of the service, or not.
        ("a", "/a", False),
        ("a", "/", False),
    ],
)
@pytest.mark.parametrize("remote", ["b2", "other"])
def test_a_sync_runs_after_those_that_write_the_cloud_folder_it_reads(
    written: str,
    read: str,
    remote: str,
    *,
    is_after: bool,
) -> None:
    down = {**_DOWNLOAD, "source": "cloud-again", "path": read}
    raw = _raw(down=down, up={**_UPLOAD, "path": written})
    # Another name for the same service, or another service.
    raw["services"]["cloud-again"] = {"type": "rclone", "remote": remote}

    config = Config.model_validate(raw)

    expected = {"up"} if is_after and remote == "b2" else set()
    assert config.sync_predecessors(config.syncs) == {"up": set(), "down": expected}


@pytest.mark.parametrize("read", ["a", "a/b"])
def test_a_loop_through_a_cloud_folder_is_refused(read: str) -> None:
    """Each sync would overwrite what the other one copied."""
    down = {**_DOWNLOAD, "destination": "copy", "path": read}
    [(kind, _)] = _problems(_raw(up=_UPLOAD, down=down))
    assert kind == _K.CYCLIC_DEPENDENCY


def test_orphans_are_of_their_own_kind() -> None:
    config = Config.model_validate(_raw(up=_UPLOAD))
    assert config.orphan_services() == [ServiceSlug("history"), ServiceSlug("hub")]
    assert config.orphan_sync_endpoints() == [
        SyncEndpointSlug("docs"),
        SyncEndpointSlug("mirrors"),
    ]
