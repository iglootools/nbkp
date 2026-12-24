"""Tests for command syncs in the config: which are accepted, and why not."""

from typing import Any

import pydantic
import pytest

from nbkp.config import CommandSyncConfig, Config, ConfigValidationErrorKind
from nbkp.config.output import format_validation_problem


def _raw(sync: dict[str, Any], **endpoint: Any) -> dict[str, Any]:  # noqa: ANN401 -- raw YAML values
    """Return a raw config with *sync*, where *endpoint* sets fields of ``out``."""
    return {
        "ssh-endpoints": {"nas": {"host": "nas.local"}, "vps": {"host": "vps.example"}},
        "volumes": {
            "here": {"type": "local", "path": "/here"},
            "there": {"type": "remote", "ssh-endpoint": "nas", "path": "/there"},
            "elsewhere": {"type": "remote", "ssh-endpoint": "vps", "path": "/else"},
        },
        "sync-endpoints": {
            "in": {"volume": "here", "subdir": "in"},
            "out": {"volume": "here", "subdir": "out", **endpoint},
            "nas-in": {"volume": "there", "subdir": "in"},
            "nas-out": {"volume": "there", "subdir": "out"},
            "vps-out": {"volume": "elsewhere"},
        },
        "syncs": {"s": {"type": "command", "command": ["tool"], **sync}},
    }


def _problems(raw: dict[str, Any]) -> list[tuple[str, str]]:
    """Return the kind and the message of each validation error of *raw*."""
    with pytest.raises(pydantic.ValidationError) as caught:
        Config.model_validate(raw)
    return [
        (
            e["type"],
            format_validation_problem(
                ConfigValidationErrorKind(e["type"]),
                e.get("ctx", {}),
            ),
        )
        for e in caught.value.errors()
    ]


@pytest.mark.parametrize(
    "sync",
    [
        {"source": "in"},
        {"destination": "out"},
        {"source": "in", "destination": "out"},
        {"source": "nas-in", "destination": "nas-out"},
    ],
)
def test_one_endpoint_or_two_on_one_host_are_accepted(sync: dict[str, Any]) -> None:
    config = Config.model_validate(_raw(sync))
    assert isinstance(config.syncs["s"], CommandSyncConfig)
    assert config.syncs["s"].endpoint_slugs == tuple(sync.values())


def test_a_sync_without_a_type_runs_rsync() -> None:
    raw = _raw({})
    raw["syncs"] = {"s": {"source": "in", "destination": "out"}}
    assert Config.model_validate(raw).syncs["s"].type == "rsync"


def test_no_endpoint_is_refused() -> None:
    [(kind, message)] = _problems(_raw({}))
    assert kind == ConfigValidationErrorKind.SYNC_WITHOUT_ENDPOINT
    assert message == "Sync 's' needs a source, a destination or both"


@pytest.mark.parametrize("field", ["command", "available-when", "dry-run-args"])
def test_a_placeholder_without_its_endpoint_is_refused(field: str) -> None:
    sync = {"source": "in", "command": ["tool"], field: ["--to={destination}"]}
    [(kind, message)] = _problems(_raw(sync))
    assert kind == ConfigValidationErrorKind.COMMAND_PLACEHOLDER_WITHOUT_ENDPOINT
    assert message == "Sync 's' uses {destination} but has no destination"


@pytest.mark.parametrize(
    ("source", "destination"),
    [("in", "nas-out"), ("nas-in", "out"), ("nas-in", "vps-out")],
)
def test_endpoints_on_two_hosts_are_refused(source: str, destination: str) -> None:
    [(kind, _)] = _problems(_raw({"source": source, "destination": destination}))
    assert kind == ConfigValidationErrorKind.COMMAND_ACROSS_HOSTS


def test_a_hard_link_destination_is_refused() -> None:
    raw = _raw({"destination": "out"}, **{"hard-link-snapshots": {"enabled": True}})
    [(kind, message)] = _problems(raw)
    assert kind == ConfigValidationErrorKind.COMMAND_HARD_LINK_DESTINATION
    assert "'out'" in message


def test_a_hard_link_source_is_accepted() -> None:
    raw = _raw({"source": "out"}, **{"hard-link-snapshots": {"enabled": True}})
    assert Config.model_validate(raw).syncs["s"].source == "out"
