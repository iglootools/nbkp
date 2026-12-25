"""Tests for the shared JSON emission helper."""

import json
from datetime import UTC, datetime
from typing import Any

import pytest

from nbkp.cliwiring.output_format import OutputFormat, echo_json
from nbkp.fsprotocol import Snapshot
from nbkp.snapshotengine.errors import SnapshotOp
from nbkp.sync import SyncFailureKind, SyncWarning, SyncWarningKind


def _emit(data: object, capsys: pytest.CaptureFixture[str]) -> Any:  # noqa: ANN401 -- json.loads's value, which the test indexes freely
    echo_json(data)
    return json.loads(capsys.readouterr().out)


class TestEchoJson:
    def test_serializes_model_with_datetime_field(
        self,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """A datetime field is the case a bare model_dump() gets wrong."""
        snapshot = Snapshot.create(datetime(2026, 3, 6, 14, 30, tzinfo=UTC))

        data = _emit(snapshot, capsys)

        assert isinstance(data, dict)
        assert data["name"] == "2026-03-06T14:30:00.000Z"
        assert isinstance(data["timestamp"], str)
        assert data["timestamp"].startswith("2026-03-06T14:30:00")

    def test_serializes_models_nested_in_containers(
        self,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """Commands pass dicts and lists of models, not bare models."""
        snapshot = Snapshot.create(datetime(2026, 3, 6, 14, 30, tzinfo=UTC))

        data = _emit({"snapshots": [snapshot], "count": 1}, capsys)

        assert isinstance(data, dict)
        assert data["count"] == 1
        assert data["snapshots"][0]["name"] == "2026-03-06T14:30:00.000Z"

    def test_passes_through_plain_structures(
        self,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        data = _emit({"provider": "keyring", "ids": ["a", "b"]}, capsys)

        assert data == {"provider": "keyring", "ids": ["a", "b"]}

    def test_writes_enum_members_in_kebab_case(
        self,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """In a dict, and in a model's field, which is dumped by another path."""
        warning = SyncWarning(
            kind=SyncWarningKind.ORPHAN_CLEANUP,
            op=SnapshotOp.UPDATE_LATEST,
        )

        data = _emit(
            {"reason": SyncFailureKind.SENTINEL_LOST, "warnings": (warning,)},
            capsys,
        )

        assert data["reason"] == "sentinel-lost"
        assert data["warnings"][0]["kind"] == "orphan-cleanup"
        assert data["warnings"][0]["op"] == "update-latest"

    def test_rejects_unsupported_types(self) -> None:
        """Unknown types still raise rather than being silently coerced."""
        with pytest.raises(TypeError, match="not JSON serializable"):
            echo_json({"path": object()})


class TestOutputFormat:
    def test_values_are_the_option_spellings(self) -> None:
        assert OutputFormat.HUMAN.value == "human"
        assert OutputFormat.JSON.value == "json"
