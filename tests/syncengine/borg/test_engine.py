"""Tests for what Borg is asked, and how its answers are read."""

import pytest

from nbkp.config import (
    BorgRetentionConfig,
    BorgService,
    BorgSyncConfig,
    Config,
    LocalVolume,
    SyncEndpoint,
)
from nbkp.syncengine.borg.engine import (
    classify_answer,
    describe_backup,
    retention_options,
)
from nbkp.syncengine.engines import minimum_versions, required_programs
from nbkp.syncengine.service import RefusalKind, ServiceState
from nbkp.syncengine.versions import parse_version

_SYNC = BorgSyncConfig(slug="s", destination="r", source="docs")


def _config(repository: str = "sftp://nas/r", sync: BorgSyncConfig = _SYNC) -> Config:
    return Config(
        volumes={"v": LocalVolume(slug="v", path="/v")},
        services={
            "r": BorgService(
                slug="r",
                type="borg",
                repository=repository,
                credential_id="p",
            ),
        },
        sync_endpoints={"docs": SyncEndpoint(slug="docs", volume="v", subdir="docs")},
        syncs={"s": sync},
    )


def test_it_needs_rclone_for_a_remote_of_rclone() -> None:
    sync = _SYNC.model_copy(update={"program": "borg2"})
    assert required_programs(sync, _config()) == ("borg2",)
    assert required_programs(sync, _config("rclone:kdrive:docs")) == (
        "borg2",
        "rclone",
    )


@pytest.mark.parametrize(
    ("version", "accepted"),
    [
        ("1.4.5", False),
        ("2.0.0b24", False),
        ("2.0.0b25", True),
        ("2.0.0b26", True),
        ("2.0.0", True),
    ],
)
def test_the_beta_of_the_tests_and_later_ones_are_run(
    version: str,
    *,
    accepted: bool,
) -> None:
    [minimum] = minimum_versions(_SYNC).values()
    found = parse_version(f"borg {version}")
    assert found is not None
    assert (found >= minimum) is accepted


def test_the_rules_become_options_of_prune() -> None:
    rules = BorgRetentionConfig(last=3, daily=7, monthly=12)
    assert retention_options(rules) == [
        "--keep=3",
        "--keep-daily=7",
        "--keep-monthly=12",
    ]
    assert retention_options(None) == []


def test_all_is_the_word_of_borg_too() -> None:
    assert retention_options(BorgRetentionConfig(daily="all")) == ["--keep-daily=all"]


def test_the_plan_says_what_is_deleted() -> None:
    sync = _SYNC.model_copy(
        update={"retention_rules": BorgRetentionConfig(last=3), "exclude": ["*.tmp"]},
    )
    assert describe_backup(sync, _config(sync=sync), resolved_endpoints={}) == (
        "back up /v/docs to sftp://nas/r",
        "with Borg 2, which is a beta",
        "without *.tmp",
        "then delete its older archives, except for --keep=3",
    )


_SSH = (
    "Error: Could not access the repository via borg serve on the remote host:"
    " BackendConnectionError('stdio server closed connection unexpectedly:\\nssh: "
)


@pytest.mark.parametrize(
    ("exit_code", "output", "state", "kind"),
    [
        (0, "", ServiceState.READY, RefusalKind.OTHER),
        (
            13,
            "Repository /r does not exist.",
            ServiceState.REFUSED,
            RefusalKind.REPOSITORY_MISSING,
        ),
        (15, "", ServiceState.REFUSED, RefusalKind.REPOSITORY_MISSING),
        (52, "", ServiceState.REFUSED, RefusalKind.WRONG_PASSWORD),
        (
            2,
            f"{_SSH}connect to host nas port 22: Connection refused')",
            ServiceState.NO_ANSWER,
            RefusalKind.OTHER,
        ),
        (
            2,
            f"{_SSH}Could not resolve hostname nas: nodename nor servname provided')",
            ServiceState.NO_ANSWER,
            RefusalKind.OTHER,
        ),
        (
            2,
            f"{_SSH}me@nas: Permission denied (publickey).')",
            ServiceState.REFUSED,
            RefusalKind.OTHER,
        ),
        (
            2,
            f"{_SSH}Host key verification failed.')",
            ServiceState.REFUSED,
            RefusalKind.OTHER,
        ),
        (124, "", ServiceState.NO_ANSWER, RefusalKind.OTHER),
    ],
)
def test_an_answer_is_told_from_an_absence(
    exit_code: int,
    output: str,
    state: ServiceState,
    kind: RefusalKind,
) -> None:
    answer = classify_answer(exit_code, output)
    assert (answer.state, answer.refusal) == (state, kind)


def test_the_reason_is_found_in_a_traceback() -> None:
    output = """Local Exception
Traceback (most recent call last):
  File "botocore/client.py", line 1, in _make_api_call
botocore.exceptions.ClientError: An error occurred (AccessDenied) when calling it

Platform: Darwin
"""
    answer = classify_answer(2, output)
    assert answer.detail == "An error occurred (AccessDenied) when calling it"


def test_a_path_is_shown_as_it_was_written() -> None:
    address = "proto='file', user=None, pass=None, host=None, port=None, path='/a b'"
    answer = classify_answer(13, f"Repository {address} does not exist.\n")
    assert answer.detail == "Repository /a b does not exist."
