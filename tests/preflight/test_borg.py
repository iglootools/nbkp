"""Tests for what preflight says of Borg syncs: their fixes, and that it is a beta."""

from io import StringIO
from pathlib import Path

import pytest
from rich.console import Console, Group

from nbkp.cliwiring.invocation import Invocation
from nbkp.config import (
    BorgService,
    BorgSyncConfig,
    Config,
    LocalVolume,
    Repository,
    RsyncSyncConfig,
    ServiceSlug,
    SyncEndpoint,
)
from nbkp.identity.findings import IdentityFindings
from nbkp.identity.lock_update import LockUpdate
from nbkp.identity.places import FoundPlace, PlaceStatus
from nbkp.identity.services import RepositoryLook
from nbkp.lockfile import Lock
from nbkp.preflight import BetaEngineWarning, find_warnings
from nbkp.preflight.output import TroubleshootContext, warnings_json
from nbkp.preflight.output.remediation.sync import format_sync_error_fix
from nbkp.preflight.output.warnings import format_warnings
from nbkp.preflight.status.sync import SyncErrorKind
from nbkp.syncengine.borg.engine import MINIMUM_VERSION
from nbkp.syncengine.service import RefusalKind

_FOUND_ID = "90af9a3fe7" + "b" * 54
_SYNC = BorgSyncConfig(slug="s", destination="r", source="data", program="borg2")
_CONFIG = Config(
    volumes={"v": LocalVolume(slug="v", path="/v")},
    services={
        "r": BorgService(
            slug="r",
            type="borg",
            repository="ssh://nas//srv/borg",
            credential_id="password",
        ),
    },
    sync_endpoints={
        "data": SyncEndpoint(slug="data", volume="v", subdir="data"),
        "copy": SyncEndpoint(slug="copy", volume="v", subdir="copy"),
    },
    syncs={
        "s": _SYNC,
        "off": _SYNC.model_copy(update={"slug": "off", "enabled": False}),
        "rsync": RsyncSyncConfig(slug="rsync", source="data", destination="copy"),
    },
)


_ANOTHER = RepositoryLook(
    _SYNC.slug,
    Repository(ServiceSlug("r")),
    "ssh://nas//srv/borg",
    FoundPlace(PlaceStatus.ANOTHER, _FOUND_ID),
)


def _fix(refusal: RefusalKind, error: SyncErrorKind) -> str:
    console = Console(file=(out := StringIO()), width=400)
    for line in format_sync_error_fix(
        _SYNC,
        error,
        TroubleshootContext(
            config=_CONFIG,
            resolved_endpoints={},
            invocation=Invocation(config_path=Path("/etc/nbkp")),
            identity=IdentityFindings((), LockUpdate(Lock(), services=(_ANOTHER,))),
        ),
        refusal_kind=refusal,
    ):
        console.print(line)
    return out.getvalue()


@pytest.mark.parametrize(
    ("refusal", "expected"),
    [
        (
            RefusalKind.REPOSITORY_MISSING,
            "-- borg2 repo-create --encryption aes256-ocb",
        ),
        (RefusalKind.WRONG_PASSWORD, "keyring set nbkp password"),
        (RefusalKind.OTHER, "-- borg2 repo-info"),
    ],
)
def test_each_refusal_has_its_fix(refusal: RefusalKind, expected: str) -> None:
    assert expected in _fix(refusal, SyncErrorKind.SERVICE_REFUSED)


def test_an_absence_can_be_tried_by_hand() -> None:
    fix = _fix(RefusalKind.OTHER, SyncErrorKind.SERVICE_UNAVAILABLE)
    assert "-- borg2 repo-info" in fix


def test_another_repository_is_looked_at_before_it_is_accepted() -> None:
    fix = _fix(RefusalKind.OTHER, SyncErrorKind.SERVICE_ID_CONFLICT)
    assert f"its id is {_FOUND_ID}" in fix
    assert "nbkp lock --service r." in fix
    assert "Its archives tell which repository it is" in fix
    assert "-- borg2 repo-list" in fix


def test_the_enabled_syncs_of_a_beta_are_warned_of() -> None:
    """A disabled sync, one that is not checked, and rsync are no risk."""
    expected = BetaEngineWarning(
        engine="borg",
        minimum_version=str(MINIMUM_VERSION),
        syncs=(_SYNC.slug,),
    )
    assert find_warnings(_CONFIG, _CONFIG.syncs) == [expected]
    assert find_warnings(_CONFIG, []) == []
    console = Console(file=(out := StringIO()), width=200)
    console.print(Group(*format_warnings([expected])))
    assert f"a beta, Borg {MINIMUM_VERSION} or later: s" in out.getvalue()
    [entry] = warnings_json([expected])
    assert entry["syncs"] == ["s"]


def test_nothing_is_said_without_a_beta() -> None:
    assert format_warnings([]) == []
