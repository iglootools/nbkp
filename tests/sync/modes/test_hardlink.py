"""Tests for nbkp.sync.modes.hardlink: snapshot dirs, --link-dest, cleanup."""

from nbkp.config import Config, RetentionConfig, RsyncOptions, SnapshotsConfig, SyncSlug
from nbkp.fsprotocol import Snapshot
from nbkp.sync.results import SyncFailureKind, SyncOutcome, SyncWarningKind
from tests.fakes import FakeCommandRunner, FakeRsync, completed
from tests.sync.runner_helpers import (
    NEW_SNAPSHOT_NAME,
    active_statuses,
    latest_refused,
    make_snapshot_config,
    run_syncs,
)


def _make_hard_link_config(retention_rules: RetentionConfig | None = None) -> Config:
    return make_snapshot_config(
        SnapshotsConfig(engine="hard-link", retention_rules=retention_rules),
    )


def _with_vanished_files_warn(config: Config) -> Config:
    sync = config.syncs[SyncSlug("s1")]
    options = RsyncOptions(vanished_files="warn")
    return config.model_copy(
        update={"syncs": {"s1": sync.model_copy(update={"rsync_options": options})}},
    )


_NEW_SNAPSHOT = f"/dst/snapshots/{NEW_SNAPSHOT_NAME}"
_VANISHED = completed(24, stderr="file has vanished: /src/cache/tmp1\n")
_PREVIOUS = Snapshot.from_name("2026-03-05T10:00:00.000Z")
_ORPHAN = "2026-03-05T12:00:00.000Z"
_DENIED = completed(1, stderr="Permission denied")


def _fresh_destination() -> FakeCommandRunner:
    """Script a destination with no snapshot yet: ``latest`` points to /dev/null."""
    return FakeCommandRunner().on("readlink", returns=completed(0, "/dev/null\n"))


def _destination_with_orphan() -> FakeCommandRunner:
    """``latest`` → _PREVIOUS, plus a newer snapshot left by a failed run."""
    return (
        FakeCommandRunner()
        .on("readlink", returns=completed(0, f"snapshots/{_PREVIOUS.name}\n"))
        .on("ls", returns=completed(0, f"{_PREVIOUS.name}\n{_ORPHAN}\n"))
    )


class TestHardLinkSync:
    def test_dry_run_never_modifies_destination(self) -> None:
        """No orphan cleanup, no snapshot dir, no latest update in dry-run."""
        config = _make_hard_link_config(retention_rules=RetentionConfig(last=2))
        _, statuses = active_statuses(config)
        statuses = {
            k: v.model_copy(update={"destination_latest_snapshot": _PREVIOUS})
            for k, v in statuses.items()
        }
        rsync, runner = FakeRsync(), _destination_with_orphan()

        results = run_syncs(
            config,
            statuses,
            dry_run=True,
            rsync=rsync,
            run_command=runner,
        )

        assert results[0].outcome == SyncOutcome.SUCCESS
        assert results[0].snapshot_path is None
        assert runner.commands == []
        kwargs = rsync.last_kwargs
        assert kwargs["dry_run"] is True
        assert kwargs["dest_suffix"] == f"snapshots/{NEW_SNAPSHOT_NAME}"
        assert kwargs["link_dest"] == f"../{_PREVIOUS.name}"

    def test_dry_run_rsync_failure_removes_nothing(self) -> None:
        config = _make_hard_link_config()
        _, statuses = active_statuses(config)
        rsync = FakeRsync([completed(23, stderr="err")])
        runner = _fresh_destination()

        results = run_syncs(
            config,
            statuses,
            dry_run=True,
            rsync=rsync,
            run_command=runner,
        )

        assert results[0].failure == SyncFailureKind.RSYNC
        assert runner.commands == []

    def test_real_run_names_snapshot_from_clock(self) -> None:
        config = _make_hard_link_config()
        _, statuses = active_statuses(config)
        rsync, runner = FakeRsync(), _fresh_destination()

        results = run_syncs(config, statuses, rsync=rsync, run_command=runner)

        assert results[0].outcome == SyncOutcome.SUCCESS
        assert results[0].snapshot_path == _NEW_SNAPSHOT
        assert results[0].warnings == ()
        assert rsync.last_kwargs["dest_suffix"] == f"snapshots/{NEW_SNAPSHOT_NAME}"
        assert runner.commands == [
            ["readlink", "/dst/latest"],
            ["ls", "/dst/snapshots"],
            ["mkdir", "-p", "/dst/snapshots"],
            ["mkdir", _NEW_SNAPSHOT],
            ["sync", "-f", "/dst/.nbkp-dst"],
            ["ln", "-sfn", f"snapshots/{NEW_SNAPSHOT_NAME}", "/dst/latest"],
        ]

    def test_orphans_removed_before_sync(self) -> None:
        config = _make_hard_link_config()
        _, statuses = active_statuses(config)
        runner = _destination_with_orphan()

        results = run_syncs(config, statuses, rsync=FakeRsync(), run_command=runner)

        assert results[0].outcome == SyncOutcome.SUCCESS
        assert runner.commands_starting_with("rm") == [
            ["rm", "-rf", f"/dst/snapshots/{_ORPHAN}"],
        ]

    def test_orphan_that_cannot_be_removed_fails_before_a_new_snapshot(self) -> None:
        """A new snapshot would move latest past the orphan, so it looks complete."""
        config = _make_hard_link_config()
        _, statuses = active_statuses(config)
        rsync = FakeRsync()
        runner = (
            _destination_with_orphan()
            .on("rm", returns=_DENIED)
            .on("find", returns=_DENIED)
        )

        results = run_syncs(config, statuses, rsync=rsync, run_command=runner)

        assert results[0].outcome == SyncOutcome.FAILED
        assert results[0].failure == SyncFailureKind.ORPHAN_CLEANUP
        assert runner.commands_starting_with("mkdir") == []
        assert runner.commands_starting_with("ln") == []
        assert rsync.calls == []

    def test_absent_latest_keeps_every_snapshot_with_a_warning(self) -> None:
        """
        A lost ``latest`` is not "no sync yet": orphan cleanup deletes nothing.

        ``run`` never attempts such a sync, since preflight refuses a missing link;
        this covers one removed after preflight.
        """
        config = _make_hard_link_config()
        _, statuses = active_statuses(config)
        runner = (
            FakeCommandRunner()
            .on("readlink", returns=completed(1))
            .on("test", "-L", returns=completed(1))
            .on("ls", returns=completed(0, f"{_PREVIOUS.name}\n{_ORPHAN}\n"))
        )

        results = run_syncs(config, statuses, rsync=FakeRsync(), run_command=runner)

        assert results[0].outcome == SyncOutcome.SUCCESS
        assert [w.kind for w in results[0].warnings] == [SyncWarningKind.ORPHAN_CLEANUP]
        assert runner.commands_starting_with("rm") == []

    def test_mkdir_failure(self) -> None:
        config = _make_hard_link_config()
        _, statuses = active_statuses(config)
        rsync = FakeRsync()
        runner = _fresh_destination().on("mkdir", returns=_DENIED)

        results = run_syncs(config, statuses, rsync=rsync, run_command=runner)

        assert results[0].failure == SyncFailureKind.MKDIR
        assert rsync.calls == []

    def test_dry_run_reports_snapshot_not_after_latest(self) -> None:
        """A dry run must not report success for a run that will be refused."""
        config = _make_hard_link_config()
        _, statuses = active_statuses(config)
        same = Snapshot.from_name(NEW_SNAPSHOT_NAME)  # what the clock would name
        statuses = {
            k: v.model_copy(update={"destination_latest_snapshot": same})
            for k, v in statuses.items()
        }
        rsync = FakeRsync()
        runner = FakeCommandRunner()

        results = run_syncs(
            config,
            statuses,
            dry_run=True,
            rsync=rsync,
            run_command=runner,
        )

        assert results[0].failure == SyncFailureKind.MKDIR
        assert latest_refused(results[0]) == NEW_SNAPSHOT_NAME
        assert rsync.calls == []
        assert runner.commands == []

    def test_refuses_snapshot_not_after_latest(self) -> None:
        """Same name as latest, or a clock behind it: no snapshot, no rsync."""
        config = _make_hard_link_config()
        _, statuses = active_statuses(config)
        same = Snapshot.from_name(NEW_SNAPSHOT_NAME)  # what the clock would name
        statuses = {
            k: v.model_copy(update={"destination_latest_snapshot": same})
            for k, v in statuses.items()
        }
        rsync = FakeRsync()
        runner = (
            FakeCommandRunner()
            .on("readlink", returns=completed(0, f"snapshots/{same.name}\n"))
            .on("ls", returns=completed(0, f"{same.name}\n"))
        )

        results = run_syncs(config, statuses, rsync=rsync, run_command=runner)

        assert results[0].failure == SyncFailureKind.MKDIR
        assert latest_refused(results[0]) == NEW_SNAPSHOT_NAME
        assert runner.commands_starting_with("mkdir") == []
        assert runner.commands_starting_with("ln") == []
        assert rsync.calls == []

    def test_rsync_failure_removes_new_snapshot_dir(self) -> None:
        config = _make_hard_link_config()
        _, statuses = active_statuses(config)
        rsync = FakeRsync([completed(23, stderr="err")])
        runner = _fresh_destination()

        results = run_syncs(config, statuses, rsync=rsync, run_command=runner)

        assert results[0].failure == SyncFailureKind.RSYNC
        assert results[0].exit_code == 23
        assert runner.commands_starting_with("rm") == [["rm", "-rf", _NEW_SNAPSHOT]]
        assert runner.commands_starting_with("ln") == []

    def test_vanished_files_fail_the_sync_by_default(self) -> None:
        config = _make_hard_link_config()
        _, statuses = active_statuses(config)
        runner = _fresh_destination()

        results = run_syncs(
            config,
            statuses,
            rsync=FakeRsync([_VANISHED]),
            run_command=runner,
        )

        assert results[0].failure == SyncFailureKind.RSYNC
        assert runner.commands_starting_with("rm") == [["rm", "-rf", _NEW_SNAPSHOT]]

    def test_vanished_files_warn_publishes_the_snapshot(self) -> None:
        """Regression: a busy source failed every run, discarding its snapshot."""
        config = _with_vanished_files_warn(_make_hard_link_config())
        _, statuses = active_statuses(config)
        runner = _fresh_destination()

        results = run_syncs(
            config,
            statuses,
            rsync=FakeRsync([_VANISHED]),
            run_command=runner,
        )

        assert results[0].outcome == SyncOutcome.SUCCESS
        assert results[0].exit_code == 24
        assert results[0].snapshot_path == _NEW_SNAPSHOT
        assert "file has vanished" in results[0].output
        assert [w.kind for w in results[0].warnings] == [
            SyncWarningKind.VANISHED_FILES,
        ]
        assert runner.commands_starting_with("rm") == []
        assert runner.commands_starting_with("ln") == [
            ["ln", "-sfn", f"snapshots/{NEW_SNAPSHOT_NAME}", "/dst/latest"],
        ]

    def test_vanished_files_warn_keeps_failing_other_exit_codes(self) -> None:
        config = _with_vanished_files_warn(_make_hard_link_config())
        _, statuses = active_statuses(config)

        results = run_syncs(
            config,
            statuses,
            rsync=FakeRsync([completed(23, stderr="err")]),
            run_command=_fresh_destination(),
        )

        assert results[0].failure == SyncFailureKind.RSYNC

    def test_snapshot_dir_removal_failure_is_a_warning(self) -> None:
        config = _make_hard_link_config()
        _, statuses = active_statuses(config)
        rsync = FakeRsync([OSError("rsync: not found")])
        runner = _fresh_destination().on("rm", returns=_DENIED)

        results = run_syncs(config, statuses, rsync=rsync, run_command=runner)

        assert results[0].failure == SyncFailureKind.RSYNC
        assert [w.kind for w in results[0].warnings] == [
            SyncWarningKind.SNAPSHOT_DIR_CLEANUP,
        ]

    def test_a_failed_flush_leaves_latest_and_is_not_tried_again(self) -> None:
        """What the disk lost is reported once: a second flush would succeed."""
        config = _make_hard_link_config()
        _, statuses = active_statuses(config)
        runner = _fresh_destination().on(
            "sync",
            returns=[completed(1, stderr="Input/output error\n"), completed(0)],
        )

        [result] = run_syncs(config, statuses, rsync=FakeRsync(), run_command=runner)

        assert result.outcome == SyncOutcome.FAILED
        assert result.failure == SyncFailureKind.FLUSH
        assert result.flush_error == "Input/output error"
        assert runner.commands_starting_with("sync") == [
            ["sync", "-f", "/dst/.nbkp-dst"],
        ]
        assert runner.commands_starting_with("ln") == []

    def test_a_host_lost_before_the_flush_fails_the_sync(self) -> None:
        config = _make_hard_link_config()
        _, statuses = active_statuses(config)
        runner = _fresh_destination().on("sync", returns=OSError("No route to host"))

        [result] = run_syncs(config, statuses, rsync=FakeRsync(), run_command=runner)

        assert result.failure == SyncFailureKind.FLUSH
        assert result.flush_error == "No route to host"

    def test_symlink_failure(self) -> None:
        config = _make_hard_link_config()
        _, statuses = active_statuses(config)
        runner = _fresh_destination().on("ln", returns=_DENIED)

        results = run_syncs(config, statuses, rsync=FakeRsync(), run_command=runner)

        assert results[0].failure == SyncFailureKind.SYMLINK

    def test_prune_failure_is_a_warning(self) -> None:
        """A complete snapshot stays a success when pruning fails."""
        config = _make_hard_link_config(retention_rules=RetentionConfig(last=1))
        _, statuses = active_statuses(config)
        runner = (
            FakeCommandRunner()
            .on(
                "readlink",
                returns=[
                    completed(0, f"snapshots/{_PREVIOUS.name}\n"),  # orphan cleanup
                    completed(0, f"snapshots/{NEW_SNAPSHOT_NAME}\n"),  # prune
                ],
            )
            .on(
                "ls",
                returns=[
                    completed(0, f"{_PREVIOUS.name}\n"),
                    completed(0, f"{_PREVIOUS.name}\n{NEW_SNAPSHOT_NAME}\n"),
                ],
            )
            .on("rm", returns=_DENIED)
        )

        results = run_syncs(config, statuses, rsync=FakeRsync(), run_command=runner)

        assert results[0].outcome == SyncOutcome.SUCCESS
        assert results[0].snapshot_path == _NEW_SNAPSHOT
        assert results[0].pruned_paths == ()
        assert [w.kind for w in results[0].warnings] == [SyncWarningKind.PRUNE]

    def test_prune_failing_partway_reports_what_it_deleted(self) -> None:
        config = _make_hard_link_config(retention_rules=RetentionConfig(last=1))
        _, statuses = active_statuses(config)
        oldest = "2026-03-04T10:00:00.000Z"
        runner = (
            FakeCommandRunner()
            .on(
                "readlink",
                returns=[
                    completed(0, f"snapshots/{_PREVIOUS.name}\n"),  # orphan cleanup
                    completed(0, f"snapshots/{NEW_SNAPSHOT_NAME}\n"),  # prune
                ],
            )
            .on(
                "ls",
                returns=[
                    completed(0, f"{oldest}\n{_PREVIOUS.name}\n"),
                    completed(0, f"{oldest}\n{_PREVIOUS.name}\n{NEW_SNAPSHOT_NAME}\n"),
                ],
            )
            .on("rm", returns=[completed(0), _DENIED])
        )

        results = run_syncs(config, statuses, rsync=FakeRsync(), run_command=runner)

        assert results[0].outcome == SyncOutcome.SUCCESS
        assert results[0].pruned_paths == (f"/dst/snapshots/{oldest}",)
        assert [w.kind for w in results[0].warnings] == [SyncWarningKind.PRUNE]

    def test_no_prune_keeps_snapshots_beyond_max(self) -> None:
        """``run --no-prune``: retention is not applied even when exceeded."""
        config = _make_hard_link_config(retention_rules=RetentionConfig(last=1))
        _, statuses = active_statuses(config)
        runner = (
            FakeCommandRunner()
            .on("readlink", returns=completed(0, f"snapshots/{_PREVIOUS.name}\n"))
            .on(
                "ls",
                returns=[
                    completed(0, f"{_PREVIOUS.name}\n"),
                    completed(0, f"{_PREVIOUS.name}\n{NEW_SNAPSHOT_NAME}\n"),
                ],
            )
        )

        results = run_syncs(
            config,
            statuses,
            prune=False,
            rsync=FakeRsync(),
            run_command=runner,
        )

        assert results[0].outcome == SyncOutcome.SUCCESS
        assert results[0].pruned_paths is None
        assert runner.commands_starting_with("rm") == []
