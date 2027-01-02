"""Tests for what restic is asked, and how its answers are read."""

import pytest

from nbkp.config import (
    Config,
    LocalVolume,
    ResticRetentionConfig,
    ResticService,
    ResticSyncConfig,
    SyncEndpoint,
)
from nbkp.syncengine.engines import required_programs
from nbkp.syncengine.restic.engine import (
    classify_answer,
    describe_transfer,
    retention_options,
)
from nbkp.syncengine.service import RefusalKind, ServiceState

_SYNC = ResticSyncConfig(slug="s", destination="r", source="docs")


def _config(repository: str = "sftp:nas:/r", sync: ResticSyncConfig = _SYNC) -> Config:
    return Config(
        volumes={"v": LocalVolume(slug="v", path="/v")},
        services={
            "r": ResticService(
                slug="r",
                type="restic",
                repository=repository,
                credential_id="p",
            ),
        },
        sync_endpoints={"docs": SyncEndpoint(slug="docs", volume="v", subdir="docs")},
        syncs={"s": sync},
    )


@pytest.mark.parametrize(
    ("repository", "programs"),
    [
        ("sftp:nas:/r", ("restic",)),
        ("s3:https://s3.example.com/b", ("restic",)),
        ("rclone:kdrive:docs", ("restic", "rclone")),
    ],
)
def test_it_needs_rclone_for_a_remote_of_rclone(
    repository: str,
    programs: tuple[str, ...],
) -> None:
    assert required_programs(_SYNC, _config(repository)) == programs


def test_the_rules_become_options_of_forget() -> None:
    rules = ResticRetentionConfig(within="7d", last=3, monthly="all")
    assert retention_options(rules) == [
        "--keep-within=7d",
        "--keep-last=3",
        "--keep-monthly=unlimited",
    ]
    assert retention_options(None) == []


def test_the_plan_says_what_is_deleted() -> None:
    sync = _SYNC.model_copy(
        update={"retention_rules": ResticRetentionConfig(last=3), "exclude": ["*.tmp"]},
    )
    assert describe_transfer(sync, _config(sync=sync), resolved_endpoints={}) == (
        "back up /v/docs to sftp:nas:/r with restic",
        "without *.tmp",
        "then delete its older snapshots, except for --keep-last=3",
    )


def test_the_plan_of_a_restore_says_what_is_replaced() -> None:
    sync = ResticSyncConfig(
        slug="back",
        source="r",
        destination="docs",
        snapshots_of="s",
        source_subdir="letters",
    )
    config = _config(sync=sync)
    [line] = describe_transfer(
        sync,
        config,
        resolved_endpoints={},
        dest_suffix="staging",
    )
    assert line == (
        "make /v/docs/staging match letters in the latest snapshot of s in sftp:nas:/r"
        " with restic"
    )


_RETRYING = "Stat(<config/>) returned error, retrying after 1.2s: "
_OFFLINE = (
    'Get "https://s3.example.com/": dial tcp: lookup s3.example.com: no such host'
)


@pytest.mark.parametrize(
    ("exit_code", "output", "state", "kind"),
    [
        (0, "", ServiceState.READY, None),
        (
            10,
            "Fatal: repository does not exist",
            ServiceState.REFUSED,
            RefusalKind.REPOSITORY_MISSING,
        ),
        (
            12,
            "Fatal: wrong password or no key found",
            ServiceState.REFUSED,
            RefusalKind.WRONG_PASSWORD,
        ),
        (1, f"Fatal: unable to open: {_OFFLINE}", ServiceState.NO_ANSWER, None),
        (124, f"{_RETRYING}{_OFFLINE}", ServiceState.NO_ANSWER, None),
        (124, "", ServiceState.NO_ANSWER, None),
    ],
)
def test_an_answer_is_told_from_an_absence(
    exit_code: int,
    output: str,
    state: ServiceState,
    kind: RefusalKind | None,
) -> None:
    answer = classify_answer(exit_code, output)
    assert answer.state is state
    if kind is not None:
        assert answer.refusal is kind


def test_wrong_keys_are_an_error_although_restic_keeps_trying() -> None:
    """It retries them for minutes, in the same words as when it is offline."""
    answer = classify_answer(124, f"{_RETRYING}Stat: Access Denied.\n")
    assert answer.state is ServiceState.REFUSED
    assert answer.detail == "Stat: Access Denied."
