"""Tests for the command engine: what it runs, and where."""

import shlex
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest
from pydantic import SecretStr

from nbkp.config import (
    CommandSyncConfig,
    Config,
    LocalVolume,
    RemoteVolume,
    SnapshotEngine,
    SnapshotsConfig,
    SshEndpoint,
    SyncEndpoint,
    Volume,
)
from nbkp.remote.resolution import resolve_all_endpoints
from nbkp.syncengine.command.availability import check_command
from nbkp.syncengine.command.command import (
    build_command,
    describe_command,
    required_programs,
    run_command,
)
from nbkp.syncengine.process import (
    NO_FILES,
    NO_SECRETS,
    Secrets,
    SentFiles,
    StopMethod,
    stoppable_remote_command,
)
from nbkp.syncengine.service import RefusalKind, ServiceAnswer, ServiceState
from tests.fakes import FakeCommandRunner, completed

_HERE = LocalVolume(slug="v", path="/here")
_THERE = RemoteVolume(slug="v", ssh_endpoint="nas", path="~/my data")
_SYNC = CommandSyncConfig(
    slug="s",
    source="in",
    destination="out",
    command=["tool", "--into={destination}", "{source}"],
    dry_run_args=["-n"],
)


def _config(
    volume: Volume = _HERE,
    source: SyncEndpoint | None = None,
    destination: SyncEndpoint | None = None,
) -> Config:
    return Config(
        ssh_endpoints={"nas": SshEndpoint(slug="nas", host="nas.local")},
        volumes={"v": volume},
        sync_endpoints={
            "in": source or SyncEndpoint(slug="in", volume="v", subdir="in"),
            "out": destination or SyncEndpoint(slug="out", volume="v", subdir="out"),
        },
        syncs={"s": _SYNC},
    )


def test_placeholders_become_the_endpoints_directories() -> None:
    cmd = build_command(_SYNC, _config(), resolved_endpoints={})
    assert cmd == ["tool", "--into=/here/out", "/here/in"]


def test_a_path_that_reads_like_a_placeholder_is_kept() -> None:
    source = SyncEndpoint(slug="in", volume="v", subdir="{destination}")
    cmd = build_command(_SYNC, _config(source=source), resolved_endpoints={})
    assert cmd[-1] == "/here/{destination}"


@pytest.mark.parametrize("engine", ["btrfs", "reflink", "zfs"])
def test_snapshots_are_read_from_latest_and_written_through_staging(
    engine: SnapshotEngine,
) -> None:
    config = _config(
        source=SyncEndpoint(
            slug="in",
            volume="v",
            subdir="in",
            snapshots=SnapshotsConfig(engine="hard-link"),
        ),
        destination=SyncEndpoint(
            slug="out",
            volume="v",
            subdir="out",
            snapshots=SnapshotsConfig(engine=engine),
        ),
    )
    cmd = build_command(_SYNC, config, resolved_endpoints={})
    assert cmd == ["tool", "--into=/here/out/staging", "/here/in/latest"]


def test_a_dry_run_appends_the_dry_run_args() -> None:
    ran: list[list[str]] = []

    def run(
        cmd: list[str],
        on_output: Callable[[str], None] | None = None,  # noqa: ARG001 -- ProcessRunner's
        **_: object,
    ) -> subprocess.CompletedProcess[str]:
        ran.append(cmd)
        return completed()

    run_command(
        _SYNC,
        _config(),
        dry_run=True,
        resolved_endpoints={},
        run_process=run,
    )

    assert ran == [["tool", "--into=/here/out", "/here/in", "-n"]]


def test_a_remote_command_is_quoted_for_the_remote_shell() -> None:
    config = _config(_THERE)
    cmd = build_command(
        _SYNC,
        config,
        resolved_endpoints=resolve_all_endpoints(config),
    )
    assert cmd[0] == "ssh"
    # The remote shell expands the ~ and splits nothing else.
    assert cmd[-1].endswith("~/'my data/in'")
    assert len(shlex.split(cmd[-1])) == len(_SYNC.command)


@pytest.mark.parametrize(
    ("volume", "stop"),
    [(_HERE, StopMethod.SIGNAL), (_THERE, StopMethod.END_OF_INPUT)],
)
def test_the_command_gets_its_secrets_and_can_be_stopped_where_it_runs(
    volume: Volume,
    stop: StopMethod,
) -> None:
    config = _config(volume)
    runs: list[tuple[list[str], StopMethod]] = []

    def run_process(
        cmd: list[str],
        on_output: Callable[[str], None] | None,  # noqa: ARG001 -- ProcessRunner's
        *,
        stop: StopMethod,
        secrets: Secrets = NO_SECRETS,
        files: SentFiles = NO_FILES,  # noqa: ARG001 -- likewise
    ) -> subprocess.CompletedProcess[str]:
        assert {k: v.get_secret_value() for k, v in secrets.items()} == {
            "TOKEN": "secret of a-token",
        }
        runs.append((cmd, stop))
        return completed()

    run_command(
        _SYNC.model_copy(update={"credentials": {"TOKEN": "a-token"}}),
        config,
        resolved_endpoints=resolve_all_endpoints(config),
        credential_fn=lambda credential_id: SecretStr(f"secret of {credential_id}"),
        run_process=run_process,
    )

    [(cmd, used)] = runs
    assert not any("secret of" in arg for arg in cmd)
    assert used is stop
    wrapper = stoppable_remote_command(["tool"]).removesuffix("tool")
    assert cmd[-1].startswith(wrapper) is (stop is StopMethod.END_OF_INPUT)


def test_required_programs_start_with_the_commands_own_and_have_no_repeat() -> None:
    sync = _SYNC.model_copy(
        update={"available_when": ["nc", "-z"], "requires": ["gzip", "tool"]},
    )
    assert required_programs(sync) == ("tool", "nc", "gzip")


def _with_file(path: Path) -> CommandSyncConfig:
    return _SYNC.model_copy(
        update={"config_files": {"CONF": str(path)}, "available_when": ["nc"]},
    )


@pytest.mark.parametrize("volume", [_HERE, _THERE])
def test_the_command_gets_the_path_here_and_a_copy_elsewhere(
    tmp_path: Path,
    volume: Volume,
) -> None:
    path = tmp_path / "a file.conf"
    path.write_text("[a]\n")
    config = _config(volume)
    given: list[tuple[list[str], SentFiles]] = []

    def run_process(
        cmd: list[str],
        on_output: Callable[[str], None] | None,  # noqa: ARG001 -- ProcessRunner's
        *,
        stop: StopMethod,  # noqa: ARG001 -- likewise
        secrets: Secrets = NO_SECRETS,  # noqa: ARG001 -- likewise
        files: SentFiles = NO_FILES,
    ) -> subprocess.CompletedProcess[str]:
        given.append((cmd, files))
        return completed()

    run_command(
        _with_file(path),
        config,
        resolved_endpoints=resolve_all_endpoints(config),
        run_process=run_process,
    )

    [(cmd, files)] = given
    if volume is _HERE:
        assert cmd[:3] == ["env", f"CONF={path}", "tool"]
        assert files == {}
    else:
        assert str(path) not in " ".join(cmd)
        assert files == {"CONF": "[a]\n"}


@pytest.mark.parametrize("volume", [_HERE, _THERE])
def test_a_missing_file_is_told_before_anything_is_asked(
    tmp_path: Path,
    volume: Volume,
) -> None:
    config = _config(volume)
    run = FakeCommandRunner()
    answer = check_command(
        _with_file(tmp_path / "gone"),
        config,
        resolve_all_endpoints(config),
        run=run,
    )
    assert answer == ServiceAnswer(
        ServiceState.FILE_REFUSED,
        str(tmp_path / "gone"),
        RefusalKind.FILE_MISSING,
    )
    assert run.calls == []


@pytest.mark.parametrize(
    ("volume", "state"),
    [(_HERE, ServiceState.READY), (_THERE, ServiceState.FILE_REFUSED)],
)
def test_only_a_file_that_is_sent_has_to_be_text(
    tmp_path: Path,
    volume: Volume,
    state: ServiceState,
) -> None:
    (tmp_path / "a.db").write_bytes(b"\0\xff")
    config = _config(volume)
    answer = check_command(
        _with_file(tmp_path / "a.db"),
        config,
        resolve_all_endpoints(config),
        run=FakeCommandRunner(),
    )
    assert answer.state is state


@pytest.mark.parametrize("volume", [_HERE, _THERE])
def test_a_preview_names_the_files(tmp_path: Path, volume: Volume) -> None:
    config = _config(volume)
    endpoints = resolve_all_endpoints(config)
    sync = _with_file(tmp_path / "a.conf")
    lines = describe_command(sync, config, resolved_endpoints=endpoints)
    copy = "" if volume is _HERE else "a copy of "
    assert lines[1:] == (f"with the path of {copy}{tmp_path}/a.conf in CONF",)
    assert describe_command(_SYNC, config, resolved_endpoints=endpoints) == ()
