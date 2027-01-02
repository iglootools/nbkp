"""Tests for the two ends of a sync: each is a sync endpoint or a service."""

import typing
from typing import Any

import pydantic
import pytest

from nbkp.config import (
    BaseSyncConfig,
    Config,
    ConfigValidationErrorKind,
    Service,
    ServiceSlug,
    SyncEndpointSlug,
    SyncSlug,
)
from nbkp.config.output import format_validation_problem
from nbkp.config.protocol.service import BaseService
from nbkp.config.protocol.sync import sync_models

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
    ("sync", "goes", "instead"),
    [
        (
            {"source": "cloud", "destination": "copy"},
            "from 'cloud' (service of type 'rclone') to sync endpoint 'copy'.",
            "set 'type' to 'rclone'",
        ),
        (
            {"source": "docs", "destination": "cloud"},
            "from sync endpoint 'docs' to 'cloud' (service of type 'rclone').",
            "set 'type' to 'rclone'",
        ),
        (
            {"type": "git", "source": "hub", "destination": "mirrors"},
            "from 'hub' (service of type 'github')",
            "set 'type' to 'forge'",
        ),
        (
            {
                "type": "command",
                "source": "docs",
                "destination": "history",
                "command": ["x"],
            },
            "to 'history' (service of type 'restic').",
            "set 'type' to 'restic'",
        ),
        (
            {"type": "forge", "source": "hub", "destination": "cloud"},
            "to 'cloud' (service of type 'rclone').",
            "No type goes this way",
        ),
        (
            {"type": "forge", "source": "docs", "destination": "mirrors"},
            "from sync endpoint 'docs'",
            "'rsync' or 'git'",
        ),
    ],
)
def test_a_sync_goes_only_where_its_type_does(
    sync: dict[str, Any],
    goes: str,
    instead: str,
) -> None:
    [(kind, message)] = _problems(_raw(s=sync))
    assert kind == _K.UNSUPPORTED_ROUTE
    assert goes in message
    assert instead in message


def test_the_message_says_where_the_type_goes() -> None:
    sync = {"type": "rclone", "source": "docs", "destination": "copy", "path": "a"}
    [(_, message)] = _problems(_raw(s=sync))
    assert (
        "Type 'rclone' only goes from sync endpoint to service of type 'rclone' or from"
        " service of type 'rclone' to sync endpoint."
    ) in message


@pytest.mark.parametrize("model", sync_models())
def test_each_type_says_where_it_goes(model: type[BaseSyncConfig]) -> None:
    """Nothing else tells what a new engine reads and writes."""
    assert model.routes


@pytest.mark.parametrize("model", typing.get_args(typing.get_args(Service)[0]))
def test_each_service_is_of_use_to_a_sync(model: type[BaseService]) -> None:
    kinds = typing.get_args(model.model_fields["type"].annotation)
    used = {
        kind
        for sync in sync_models()
        for route in sync.routes
        for kind in (*route.sources, *route.destinations)
    }
    assert {*kinds} <= used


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
