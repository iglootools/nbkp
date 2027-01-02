"""
Tests for `nbkp run`.

The JSON payload and the abort message are tested from plain pipeline
results; the command itself runs against a fake NAS (``tests.nas``) through
an injected runtime, with a fake rsync.
"""

import json
import subprocess
import threading
from collections.abc import Callable
from io import StringIO
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr
from rich.console import Console

from nbkp.backup.output.pipeline import abort_message, run_json
from nbkp.backup.pipeline import PipelineResult
from nbkp.cli import app
from nbkp.cliwiring.credentials import prompt_credential
from nbkp.cliwiring.output_format import echo_json
from nbkp.config import (
    CommandSyncConfig,
    Config,
    CredentialProvider,
    LocalVolume,
    SyncEndpoint,
    SyncSlug,
    VolumeSlug,
)
from nbkp.config.testkit import write_config
from nbkp.disks import UmountResult
from nbkp.policy import Strictness
from nbkp.preflight import SyncErrorKind, SyncStatus
from nbkp.remote.dispatch import build_tool_lookup_args
from nbkp.runlock import hold_run_lock
from nbkp.sync import ProgressMode, SyncFailureKind, SyncResult
from nbkp.sync.testkit.seed import create_seed_sentinels
from tests.fakes import (
    BodyError,
    FakeCommandRunner,
    FakeRsync,
    FakeRunLock,
    completed,
    fake_runtime,
)
from tests.fixtures.cli import runner
from tests.fixtures.disks import (
    BUSY,
    LOCK_FAILED,
    encrypted_volume,
    locked_drive_host,
    mounted_drive_host,
    with_encrypted_volume,
)
from tests.fixtures.preflight import (
    preflight,
    sample_all_active_sync_statuses,
    sample_all_active_vol_statuses,
    sample_config,
    sample_error_sync_statuses,
    sample_sentinel_only_sync_statuses,
    sample_sync_statuses_with_snapshots,
    sample_vol_statuses,
)
from tests.nas import healthy_nas, nas_config
from tests.preflight.fake_hosts import FAILS, healthy_host


def _login_config(tmp_path: Path) -> Path:
    """Write a config with one local command sync, whose credential is prompted for."""
    config = Config(
        credential_provider=CredentialProvider.PROMPT,
        volumes={"v": LocalVolume(slug="v", path=str(tmp_path / "v"))},
        sync_endpoints={"in": SyncEndpoint(slug="in", volume="v")},
        syncs={
            "login": CommandSyncConfig(
                slug="login",
                source="in",
                command=["sh", "-c", 'test -n "$TOKEN"'],
                credentials={"TOKEN": "a-token"},
            ),
        },
    )
    (tmp_path / "v").mkdir()
    create_seed_sentinels(config)
    return write_config(tmp_path, config)


_DONE = subprocess.CompletedProcess(args=[], returncode=0, stdout="done", stderr="")
_HINT = "nbkp preflight troubleshoot -c conf -N private"


def _ok(slug: SyncSlug, *, dry_run: bool = False) -> SyncResult:
    return SyncResult.succeeded(slug, dry_run=dry_run, proc=_DONE)


def _as_json(data: object, capsys: pytest.CaptureFixture[str]) -> Any:  # noqa: ANN401 -- json.loads's value, which the test indexes freely
    """Return *data* as ``-o json`` prints it."""
    echo_json(data)
    return json.loads(capsys.readouterr().out)


def _ran(
    config: Config,
    sync_statuses: dict[SyncSlug, SyncStatus],
    results: list[SyncResult],
) -> PipelineResult:
    return PipelineResult(
        preflight=preflight(sample_all_active_vol_statuses(config), sync_statuses),
        results=results,
        has_preflight_errors=False,
        has_sync_failures=False,
    )


def _aborted(config: Config) -> PipelineResult:
    vol_s = sample_vol_statuses(config)
    return PipelineResult(
        preflight=preflight(vol_s, sample_error_sync_statuses(config, vol_s)),
        results=[],
        has_preflight_errors=True,
        has_sync_failures=False,
    )


class TestRunJson:
    def test_completed_run(self, capsys: pytest.CaptureFixture[str]) -> None:
        config = sample_config()
        vol_s = sample_all_active_vol_statuses(config)
        pipeline = _ran(
            config,
            sample_all_active_sync_statuses(config, vol_s),
            [_ok(SyncSlug("photos-to-nas"))],
        )

        data = _as_json(run_json(pipeline, None, [], dry_run=False), capsys)

        assert [v["slug"] for v in data["volumes"]] == ["local-data", "nas"]
        assert [s["slug"] for s in data["syncs"]] == ["photos-to-nas"]
        assert [(r["sync_slug"], r["outcome"]) for r in data["results"]] == [
            ("photos-to-nas", "success"),
        ]
        assert data["umount"] == []
        assert "hint" not in data
        assert "dry_run" not in data

    def test_aborted_run_carries_the_hint(
        self,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        data = _as_json(
            run_json(_aborted(sample_config()), _HINT, [], dry_run=False),
            capsys,
        )

        assert data["results"] == []
        assert data["hint"] == _HINT

    def test_snapshot_timestamps_serialize(
        self,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """
        Regression: statuses carrying a snapshot broke JSON serialization.

        `run` is the command where this matters most, since scripting it is
        the reason to ask for JSON at all — and any destination that has ever
        completed a sync has a populated ``latest``.
        """
        config = sample_config()
        vol_s = sample_all_active_vol_statuses(config)
        pipeline = _ran(
            config,
            sample_sync_statuses_with_snapshots(config, vol_s),
            [_ok(SyncSlug("photos-to-nas"))],
        )

        data = _as_json(run_json(pipeline, None, [], dry_run=False), capsys)

        assert data["syncs"][0]["destination_latest_snapshot"]["timestamp"].startswith(
            "2026-03-06T14:30:00",
        )

    def test_umount_outcomes(self, capsys: pytest.CaptureFixture[str]) -> None:
        config = sample_config()
        vol_s = sample_all_active_vol_statuses(config)
        pipeline = _ran(
            config,
            sample_all_active_sync_statuses(config, vol_s),
            [_ok(SyncSlug("photos-to-nas"))],
        )
        umounts = [UmountResult(VolumeSlug("plain"), success=True), LOCK_FAILED]

        data = _as_json(run_json(pipeline, None, umounts, dry_run=False), capsys)

        assert data["umount"] == [
            {"volume": "plain", "success": True},
            {
                "volume": "enc",
                "success": False,
                "failure_reason": "lock-failed",
                "detail": "lock failed (exit 1): busy",
                "failure": {"step": "lock", "exit_code": 1, "message": "busy"},
                "warning": "volume still unlocked, manual lock needed",
            },
        ]


def _render(renderable: object) -> str:
    buf = StringIO()
    Console(file=buf, width=200, color_system=None).print(renderable)
    return buf.getvalue()


class TestAbortMessage:
    def test_lists_the_offending_syncs_and_suggests_troubleshoot(self) -> None:
        text = _render(
            abort_message(_aborted(sample_config()), Strictness.IGNORE_INACTIVE, _HINT),
        )

        assert "Aborting: preflight checks found errors in 1 sync:" in text
        assert "  photos-to-nas: destination endpoint inactive" in text
        assert f"Run {_HINT} for step-by-step fixes." in text

    def test_does_not_list_disabled_syncs(self) -> None:
        """
        Under ignore-none, a disabled sync is not listed as offending.

        An inactive sync aborts the run, but a disabled one is never fatal.
        """
        config = sample_config()
        vol_s = sample_all_active_vol_statuses(config)
        sync_s = sample_sentinel_only_sync_statuses(config, vol_s)
        sync_s[SyncSlug("off")] = sync_s[SyncSlug("photos-to-nas")].model_copy(
            update={"slug": "off", "errors": [SyncErrorKind.DISABLED]},
        )
        pipeline = PipelineResult(
            preflight=preflight(vol_s, sync_s),
            results=[],
            has_preflight_errors=True,
            has_sync_failures=False,
        )

        text = _render(abort_message(pipeline, Strictness.IGNORE_NONE, _HINT))

        assert "found errors in 1 sync:" in text
        assert "photos-to-nas:" in text
        assert "off:" not in text


@pytest.fixture
def nas_config_file(tmp_path: Path, chdir: Callable[[Path], None]) -> str:
    """
    Write the config to ``conf`` (two syncs on the fake NAS).

    Relative to the working directory, so that suggested commands show it as given.
    """
    chdir(tmp_path)
    (tmp_path / "conf").mkdir()
    write_config(tmp_path / "conf", nas_config(syncs=("photos", "music")))
    return "conf"


def _invoke(
    config_file: str,
    *args: str,
    run: FakeCommandRunner | None = None,
    rsync: FakeRsync | None = None,
) -> tuple[int, str]:
    result = runner.invoke(
        app,
        ["run", "-c", config_file, *args],
        obj=fake_runtime(run=run or healthy_nas(), rsync=rsync),
    )
    return result.exit_code, result.output


class TestRunCommand:
    def test_ignore_all_strictness_is_a_usage_error(
        self,
        nas_config_file: str,
    ) -> None:
        """The mode that ran syncs despite infrastructure errors is gone."""
        rsync = FakeRsync()

        exit_code, output = _invoke(
            nas_config_file,
            "--strictness",
            "ignore-all",
            rsync=rsync,
        )

        assert exit_code == 2
        assert "ignore-all" in output
        assert rsync.calls == []

    def test_successful_run(self, nas_config_file: str) -> None:
        rsync = FakeRsync()

        exit_code, output = _invoke(nas_config_file, "-o", "json", rsync=rsync)

        assert exit_code == 0
        data = json.loads(output)
        assert [(r["sync_slug"], r["outcome"]) for r in data["results"]] == [
            ("photos", "success"),
            ("music", "success"),
        ]
        assert "hint" not in data
        assert rsync.synced == ["photos", "music"]

    def test_human_output_shows_the_checks_before_the_results(
        self,
        nas_config_file: str,
    ) -> None:
        rsync = FakeRsync(streamed="rsync-live-output\n")

        exit_code, output = _invoke(nas_config_file, rsync=rsync)

        assert exit_code == 0
        assert output.index("Volumes:") < output.index("Sync Results")
        # Without --progress a spinner stands in for rsync's own output.
        assert "rsync-live-output" not in output

    def test_an_exception_during_a_sync_stops_the_spinner(
        self,
        nas_config_file: str,
    ) -> None:
        rsync = FakeRsync([BodyError()])
        threads_before = set(threading.enumerate())

        result = runner.invoke(
            app,
            ["run", "-c", nas_config_file, "-s", "photos"],
            obj=fake_runtime(run=healthy_nas(), rsync=rsync),
        )

        assert isinstance(result.exception, BodyError)
        # A running spinner keeps a refresh thread redrawing over the traceback;
        # a stopped one's thread exits on its next tick.
        left = set(threading.enumerate()) - threads_before
        for thread in left:
            thread.join(timeout=1)
        assert not [t for t in left if t.is_alive()]

    def test_a_prompt_during_a_sync_hides_the_spinner(self, tmp_path: Path) -> None:
        """The spinner's redraws would garble what the user types."""
        config_path = _login_config(tmp_path)
        threads_before = set(threading.enumerate())
        drawing: list[threading.Thread] = []

        def prompt(_credential_id: str) -> SecretStr:
            # A stopped spinner's refresh thread exits on its next tick.
            for thread in set(threading.enumerate()) - threads_before:
                thread.join(timeout=1)
                drawing.extend([thread] if thread.is_alive() else [])
            return SecretStr("s3cret")

        result = runner.invoke(
            app,
            ["run", "-c", str(config_path)],
            obj=fake_runtime(run=healthy_host(), prompt_credential=prompt),
        )

        assert result.exit_code == 0, result.output
        assert drawing == []
        assert "s3cret" not in result.output

    def test_human_dry_run_names_the_credentials(self, tmp_path: Path) -> None:
        result = runner.invoke(
            app,
            ["run", "--dry-run", "-c", str(_login_config(tmp_path))],
            obj=fake_runtime(run=healthy_host()),
        )

        assert result.exit_code == 0, result.output
        assert "with TOKEN from the credential 'a-token'" in result.output

    def test_failed_rsync_fails_the_run(self, nas_config_file: str) -> None:
        rsync = FakeRsync([completed(23, stderr="partial transfer")])

        exit_code, output = _invoke(
            nas_config_file,
            "-s",
            "photos",
            "-o",
            "json",
            rsync=rsync,
        )

        assert exit_code == 1
        [result] = json.loads(output)["results"]
        assert (result["outcome"], result["failure"]) == ("failed", "rsync")

    def test_dry_run_of_selected_syncs(self, nas_config_file: str) -> None:
        rsync = FakeRsync()
        run = healthy_nas()

        exit_code, output = _invoke(
            nas_config_file,
            "--dry-run",
            "--sync",
            "photos",
            "-o",
            "json",
            run=run,
            rsync=rsync,
        )

        assert exit_code == 0
        data = json.loads(output)
        assert data["dry_run"] is True
        [result] = data["results"]
        assert (result["sync_slug"], result["dry_run"]) == ("photos", True)
        assert rsync.synced == ["photos"]
        assert rsync.last_kwargs["dry_run"] is True
        # Preflight checks only the selected sync's endpoints.
        assert [cmd for cmd in run.commands if any("music" in a for a in cmd)] == []

    def test_human_dry_run_previews_the_rsync_commands(
        self,
        nas_config_file: str,
    ) -> None:
        exit_code, output = _invoke(nas_config_file, "--dry-run", rsync=FakeRsync())

        assert exit_code == 0
        preview = output.index("[dry-run] Sync commands:")
        assert preview < output.index("[dry-run] Sync results:")
        # The panel holding them is a block of dry-run output too.
        assert output.index("[dry-run] Sync Results") < preview
        assert "rsync " in output[preview:]

    def test_human_run_does_not_preview_the_commands(
        self,
        nas_config_file: str,
    ) -> None:
        exit_code, output = _invoke(nas_config_file, rsync=FakeRsync())

        assert exit_code == 0
        assert "Sync commands:" not in output

    def test_progress_streams_rsync_output(self, nas_config_file: str) -> None:
        rsync = FakeRsync(streamed="rsync-live-output\n")

        exit_code, output = _invoke(
            nas_config_file,
            "--progress",
            "per-file",
            rsync=rsync,
        )

        assert exit_code == 0
        assert rsync.last_kwargs["progress"] is ProgressMode.PER_FILE
        assert "rsync-live-output" in output


def _source_sentinel_missing() -> FakeCommandRunner:
    return healthy_nas(
        FakeCommandRunner().on("test", "-f", "/data/photos/.nbkp-src", returns=FAILS),
    )


def _source_volume_missing() -> FakeCommandRunner:
    return healthy_nas(
        FakeCommandRunner().on("test", "-f", "/data/.nbkp-vol", returns=FAILS),
    )


class TestPreflightAbort:
    def test_infrastructure_error_aborts_before_any_sync(
        self,
        tmp_path: Path,
    ) -> None:
        config_file = write_config(
            tmp_path,
            nas_config(syncs=("photos", "music"), snapshots="btrfs"),
        )
        rsync = FakeRsync()
        btrfs_missing = healthy_nas(
            FakeCommandRunner().on(*build_tool_lookup_args("btrfs"), returns=FAILS),
        )

        exit_code, output = _invoke(str(config_file), run=btrfs_missing, rsync=rsync)

        assert exit_code == 1
        assert "Aborting: preflight checks found errors in 2 syncs:" in output
        assert rsync.calls == []

    def test_missing_rsync_skips_the_syncs_that_use_it_and_fails_the_run(
        self,
        nas_config_file: str,
    ) -> None:
        rsync = FakeRsync()
        rsync_missing = healthy_nas(
            FakeCommandRunner().on(*build_tool_lookup_args("rsync"), returns=FAILS),
        )

        exit_code, output = _invoke(
            nas_config_file,
            "-o",
            "json",
            run=rsync_missing,
            rsync=rsync,
        )

        assert exit_code == 1
        results = {
            r["sync_slug"]: r["preflight_errors"] for r in json.loads(output)["results"]
        }
        tool_error = ["engine-tool-unavailable"]
        assert results == {"music": tool_error, "photos": tool_error}
        assert rsync.calls == []

    def test_inactive_syncs_are_skipped_by_default(self, nas_config_file: str) -> None:
        rsync = FakeRsync()

        exit_code, output = _invoke(
            nas_config_file,
            "-o",
            "json",
            run=_source_volume_missing(),
            rsync=rsync,
        )

        assert exit_code == 0
        outcomes = {r["sync_slug"]: r["failure"] for r in json.loads(output)["results"]}
        inactive = SyncFailureKind.INACTIVE.value
        assert outcomes == {"music": inactive, "photos": inactive}
        assert rsync.calls == []

    def test_a_folder_without_its_sentinel_stops_its_sync_alone(
        self,
        nas_config_file: str,
    ) -> None:
        """Its drive is the right one, so the folder is not one that is away."""
        rsync = FakeRsync()

        exit_code, output = _invoke(
            nas_config_file,
            "-o",
            "json",
            run=_source_sentinel_missing(),
            rsync=rsync,
        )

        assert exit_code == 1
        outcomes = {r["sync_slug"]: r["failure"] for r in json.loads(output)["results"]}
        assert outcomes == {"music": None, "photos": SyncFailureKind.PREFLIGHT.value}
        assert rsync.synced == ["music"]

    def test_inactive_sync_aborts_under_ignore_none(self, nas_config_file: str) -> None:
        rsync = FakeRsync()

        exit_code, output = _invoke(
            nas_config_file,
            "--strictness",
            "ignore-none",
            run=_source_volume_missing(),
            rsync=rsync,
        )

        assert exit_code == 1
        assert "found errors in 2 syncs:" in output
        assert "photos: source endpoint inactive" in output
        assert "nbkp preflight troubleshoot -S ignore-none -c conf" in output
        assert rsync.calls == []

    def test_json_hint_carries_config_and_network_flags(
        self,
        nas_config_file: str,
    ) -> None:
        exit_code, output = _invoke(
            nas_config_file,
            "-N",
            "private",
            "-S",
            "ignore-none",
            "-o",
            "json",
            run=_source_sentinel_missing(),
        )

        assert exit_code == 1
        data = json.loads(output)
        assert data["results"] == []
        # Location flags are covered by TestTroubleshootCommand: this config
        # defines no locations, so the CLI rejects them here.
        assert data["hint"] == (
            "nbkp preflight troubleshoot -S ignore-none -c conf -N private"
        )

    def test_json_hint_leaves_the_drives_alone_when_the_run_did(
        self,
        nas_config_file: str,
    ) -> None:
        exit_code, output = _invoke(
            nas_config_file,
            "--no-mount",
            "-S",
            "ignore-none",
            "-o",
            "json",
            run=_source_sentinel_missing(),
        )

        assert exit_code == 1
        assert json.loads(output)["hint"] == (
            "nbkp preflight troubleshoot -S ignore-none --no-mount -c conf"
        )


class TestUnknownSyncFilter:
    def test_unknown_sync_is_an_error(self, nas_config_file: str) -> None:
        run = healthy_nas()

        exit_code, output = _invoke(
            nas_config_file,
            "-o",
            "json",
            "--sync",
            "nope",
            run=run,
        )

        assert exit_code == 2
        error = json.loads(output)["error"]
        assert (error["reason"], error["names"]) == ("unknown-sync", ["nope"])
        assert run.calls == []

    def test_unknown_sync_is_reported_on_stderr(self, tmp_path: Path) -> None:
        config_path = write_config(tmp_path, sample_config())

        result = runner.invoke(app, ["run", "-c", str(config_path), "--sync", "nope"])

        assert result.exit_code == 2
        assert "unknown sync name(s): nope" in result.stderr
        assert "photos-to-nas" in result.stderr


class TestRunLock:
    """One run at a time: the lock is taken before anything is mounted."""

    def test_a_held_lock_stops_the_run_before_anything_runs(
        self,
        nas_config_file: str,
        tmp_path: Path,
    ) -> None:
        state_home = tmp_path / "state"
        lock_path = state_home / "nbkp" / "run.lock"
        nas, rsync = healthy_nas(), FakeRsync()
        runtime = fake_runtime(
            run=nas,
            rsync=rsync,
            environ={"XDG_STATE_HOME": str(state_home)},
            run_lock=hold_run_lock,
        )

        with hold_run_lock(lock_path):
            result = runner.invoke(
                app,
                ["run", "-c", nas_config_file, "-o", "json"],
                obj=runtime,
            )

        assert result.exit_code == 1
        error = json.loads(result.stdout)["error"]
        assert error["reason"] == "run-in-progress"
        assert error["lock_path"] == str(lock_path)
        assert "Wait for it to finish" in error["message"]
        assert nas.commands == []
        assert rsync.synced == []

    def test_a_held_lock_is_reported_on_stderr(
        self,
        nas_config_file: str,
        tmp_path: Path,
    ) -> None:
        state_home = tmp_path / "state"
        runtime = fake_runtime(
            environ={"XDG_STATE_HOME": str(state_home)},
            run_lock=hold_run_lock,
        )

        with hold_run_lock(state_home / "nbkp" / "run.lock"):
            result = runner.invoke(app, ["run", "-c", nas_config_file], obj=runtime)

        assert result.exit_code == 1
        assert "another nbkp command" in result.stderr

    def test_a_run_takes_the_lock_under_xdg_state_home(
        self,
        nas_config_file: str,
        tmp_path: Path,
    ) -> None:
        lock = FakeRunLock()
        runtime = fake_runtime(
            run=healthy_nas(),
            environ={"XDG_STATE_HOME": str(tmp_path / "state")},
            run_lock=lock,
        )

        result = runner.invoke(app, ["run", "-c", nas_config_file], obj=runtime)

        assert result.exit_code == 0, result.output
        assert lock.paths == [tmp_path / "state" / "nbkp" / "run.lock"]

    def test_a_dry_run_that_mounts_takes_the_lock(self, tmp_path: Path) -> None:
        config_path = write_config(tmp_path, with_encrypted_volume(nas_config()))
        lock = FakeRunLock()
        runtime = fake_runtime(
            run=healthy_nas(mounted_drive_host(completed())),
            run_lock=lock,
        )

        result = runner.invoke(
            app,
            ["run", "-c", str(config_path), "--dry-run"],
            obj=runtime,
        )

        assert result.exit_code == 0, result.output
        assert len(lock.paths) == 1

    def test_a_dry_run_with_no_mount_managed_volume_does_not(
        self,
        nas_config_file: str,
    ) -> None:
        lock = FakeRunLock()
        runtime = fake_runtime(run=healthy_nas(), run_lock=lock)

        result = runner.invoke(
            app,
            ["run", "-c", nas_config_file, "--dry-run"],
            obj=runtime,
        )

        assert result.exit_code == 0, result.output
        assert lock.paths == []

    def test_a_dry_run_without_mount_does_not(
        self,
        nas_config_file: str,
    ) -> None:
        lock = FakeRunLock()
        runtime = fake_runtime(run=healthy_nas(), run_lock=lock)

        result = runner.invoke(
            app,
            ["run", "-c", nas_config_file, "--dry-run", "--no-mount"],
            obj=runtime,
        )

        assert result.exit_code == 0, result.output
        assert lock.paths == []


class TestUmountFailure:
    def test_failed_lock_fails_a_successful_run(self, tmp_path: Path) -> None:
        config = nas_config()
        config = config.model_copy(
            update={"volumes": {**config.volumes, "enc": encrypted_volume()}},
        )
        config_path = write_config(tmp_path, config)

        result = runner.invoke(
            app,
            ["run", "-c", str(config_path), "-o", "json"],
            obj=fake_runtime(run=healthy_nas(mounted_drive_host(BUSY))),
        )

        assert result.exit_code == 1
        data = json.loads(result.stdout)
        assert data["results"][0]["outcome"] == "success"
        [umount] = data["umount"]
        assert umount["volume"] == "enc"
        assert umount["success"] is False
        assert umount["failure_reason"] == "lock-failed"
        assert umount["warning"] == "volume still unlocked, manual lock needed"

    def test_a_run_that_raises_still_reports_it(self, tmp_path: Path) -> None:
        config = nas_config()
        config = config.model_copy(
            update={"volumes": {**config.volumes, "enc": encrypted_volume()}},
        )
        config_path = write_config(tmp_path, config)

        result = runner.invoke(
            app,
            ["run", "-c", str(config_path), "-o", "json"],
            obj=fake_runtime(
                run=healthy_nas(mounted_drive_host(BUSY)),
                rsync=FakeRsync(responses=[BodyError()]),
            ),
        )

        assert isinstance(result.exception, BodyError)
        assert "Umount failed: enc: lock failed (exit 1): busy" in result.stderr


class TestPromptProvider:
    def test_asks_for_the_passphrase_at_unlock(self, tmp_path: Path) -> None:
        config = nas_config()
        config = config.model_copy(
            update={
                "credential_provider": CredentialProvider.PROMPT,
                "volumes": {**config.volumes, "enc": encrypted_volume()},
            },
        )
        config_path = write_config(tmp_path, config)
        run = healthy_nas(locked_drive_host())

        result = runner.invoke(
            app,
            ["run", "-c", str(config_path)],
            obj=fake_runtime(run=run, prompt_credential=prompt_credential),
            input="typed-secret\n",
        )

        assert result.exit_code == 0, result.output
        assert "Secret for enc: " in result.output
        assert "typed-secret" not in result.output
        [unlock] = [c for c in run.calls if c.cmd[:2] == ["udisksctl", "unlock"]]
        assert unlock.stdin == "typed-secret"
