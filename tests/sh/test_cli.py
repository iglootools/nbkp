import stat
from collections.abc import Callable
from pathlib import Path

import pytest

from nbkp.cli import app
from nbkp.config import CommandSyncConfig, Config
from nbkp.config.testkit import write_config
from nbkp.sh.cli.sh_cmd import write_script_file
from tests.fakes import FIXED_NOW, FakeCommandRunner, completed, fake_runtime
from tests.fixtures.cli import runner
from tests.fixtures.config import write_raw_config
from tests.fixtures.preflight import sample_config
from tests.sh.test_sh import mount_managed_config


class TestShCommand:
    def test_generates_script(self, tmp_path: Path) -> None:
        config_path = write_config(tmp_path, sample_config())

        result = runner.invoke(app, ["sh", "--config", str(config_path)])
        assert result.exit_code == 0
        assert "#!/bin/bash" in result.output
        assert "set -euo pipefail" in result.output
        assert "sync_photos_to_nas()" in result.output

    def test_config_path_in_header(self, tmp_path: Path) -> None:
        config_path = write_config(tmp_path, sample_config())

        result = runner.invoke(app, ["sh", "--config", str(config_path)])
        assert result.exit_code == 0
        assert f"# Config: {config_path}" in result.output

    def test_output_file(self, tmp_path: Path) -> None:
        config_path = write_config(tmp_path, sample_config())
        out = tmp_path / "backup.sh"

        result = runner.invoke(
            app,
            ["sh", "--config", str(config_path), "-o", str(out)],
        )
        assert result.exit_code == 0
        assert out.exists()
        content = out.read_text(encoding="utf-8")
        assert "#!/bin/bash" in content
        assert "sync_photos_to_nas()" in content
        mode = out.stat().st_mode
        assert mode & stat.S_IXUSR
        assert mode & stat.S_IXGRP

    def test_unwritable_output_directory_is_reported(self, tmp_path: Path) -> None:
        config_path = write_config(tmp_path, sample_config())
        locked = tmp_path / "locked"
        locked.mkdir(mode=0o500)
        try:
            result = runner.invoke(
                app,
                ["sh", "--config", str(config_path), "-o", str(locked / "backup.sh")],
            )
        finally:
            locked.chmod(0o700)

        assert result.exit_code == 1
        assert "Error: cannot write" in result.stderr
        assert result.exception is None or isinstance(result.exception, SystemExit)

    def test_output_file_reported_relative_to_cwd(
        self,
        tmp_path: Path,
        chdir: Callable[[Path], None],
    ) -> None:
        chdir(tmp_path)
        (tmp_path / "out").mkdir()
        write_config(tmp_path, sample_config())

        result = runner.invoke(
            app,
            ["sh", "--config", ".", "-o", "out/backup.sh"],
        )
        assert result.exit_code == 0
        assert "Written to out/backup.sh" in result.output

    def test_relative_without_output_file(self) -> None:
        result = runner.invoke(
            app,
            ["sh", "--config", "/fake.yaml", "--relative-src"],
        )
        assert result.exit_code == 2

    def test_relative_with_output_file(self, tmp_path: Path) -> None:
        config_path = write_config(tmp_path, sample_config())
        out = tmp_path / "backup.sh"

        result = runner.invoke(
            app,
            [
                "sh",
                "--config",
                str(config_path),
                "-o",
                str(out),
                "--relative-src",
            ],
        )
        assert result.exit_code == 0
        assert out.exists()
        content = out.read_text(encoding="utf-8")
        assert "NBKP_SCRIPT_DIR" in content

    def test_config_error(self, tmp_path: Path) -> None:
        bad = write_raw_config(
            tmp_path,
            "volumes:\n  v:\n    type: ftp\n    path: /x\n",
        )

        result = runner.invoke(app, ["sh", "--config", str(bad)])
        assert result.exit_code == 2

    def test_volume_without_path_is_a_config_error_not_a_traceback(
        self,
        tmp_path: Path,
    ) -> None:
        config_path = write_config(tmp_path, mount_managed_config())
        # findmnt exits 1, silently, when nothing is mounted from the device.
        not_mounted = FakeCommandRunner().on("findmnt", returns=completed(returncode=1))

        result = runner.invoke(
            app,
            ["sh", "--config", str(config_path)],
            obj=fake_runtime(run=not_mounted),
        )

        assert result.exit_code == 2
        assert isinstance(result.exception, SystemExit)
        assert "volume 'dst' has no 'path'" in result.output
        assert "because it is not mounted" in result.output

    def test_volume_without_path_uses_its_current_mountpoint(
        self,
        tmp_path: Path,
    ) -> None:
        config_path = write_config(tmp_path, mount_managed_config())
        mounted = FakeCommandRunner().on(
            "findmnt",
            returns=completed(stdout="/dev/sdb1 /run/media/backup/usb\n"),
        )

        result = runner.invoke(
            app,
            ["sh", "--config", str(config_path)],
            obj=fake_runtime(run=mounted),
        )

        assert result.exit_code == 0, result.output
        assert "/run/media/backup/usb/backup" in result.stdout
        assert "using its current mountpoint /run/media/backup/usb" in result.stderr

    def test_output_file_is_replaced_not_rewritten_in_place(
        self,
        tmp_path: Path,
    ) -> None:
        """A copy of the script already running keeps reading the old file."""
        config_path = write_config(tmp_path, sample_config())
        out = tmp_path / "backup.sh"
        out.write_text("#!/bin/bash\n# old\n", encoding="utf-8")
        out.chmod(0o700)

        with out.open(encoding="utf-8") as running:
            result = runner.invoke(
                app,
                ["sh", "--config", str(config_path), "-o", str(out)],
            )
            assert running.read() == "#!/bin/bash\n# old\n"

        assert result.exit_code == 0
        assert "sync_photos_to_nas()" in out.read_text(encoding="utf-8")
        assert stat.S_IMODE(out.stat().st_mode) == 0o710
        assert [p.name for p in tmp_path.iterdir() if p.name.startswith(".")] == []

    def test_header_timestamp_comes_from_the_runtime_clock(
        self,
        tmp_path: Path,
    ) -> None:
        config_path = write_config(tmp_path, sample_config())

        result = runner.invoke(
            app,
            ["sh", "--config", str(config_path)],
            obj=fake_runtime(),
        )

        assert result.exit_code == 0
        stamp = FIXED_NOW.isoformat(timespec="seconds").replace("+00:00", "Z")
        assert f"# Generated by nbkp sh — {stamp}" in result.output


class TestWriteScriptFile:
    def test_failed_rename_leaves_no_temporary_file(self, tmp_path: Path) -> None:
        # The CLI refuses a directory as --output-file, so this calls the writer
        # directly: renaming over a non-empty directory is a real failure after
        # the temporary file was written.
        target = tmp_path / "backup.sh"
        target.mkdir()
        (target / "keep").write_text("", encoding="utf-8")

        with pytest.raises(IsADirectoryError):
            write_script_file(target, "#!/bin/bash\n")

        assert [p.name for p in tmp_path.iterdir()] == ["backup.sh"]


def _with_command_sync(*, enabled: bool) -> Config:
    config = sample_config()
    sync = CommandSyncConfig(
        slug="export",
        source=next(iter(config.sync_endpoints)),
        command=["export", "{source}"],
        enabled=enabled,
    )
    return config.model_copy(update={"syncs": {**config.syncs, "export": sync}})


class TestCommandSync:
    def test_an_enabled_one_is_refused_by_name(self, tmp_path: Path) -> None:
        config_path = write_config(tmp_path, _with_command_sync(enabled=True))
        out = tmp_path / "backup.sh"

        result = runner.invoke(
            app,
            ["sh", "--config", str(config_path), "-o", str(out)],
        )

        assert result.exit_code == 2
        assert "sync 'export' has type 'command'" in result.output
        assert not out.exists()

    def test_a_disabled_one_is_left_as_a_comment(self, tmp_path: Path) -> None:
        config_path = write_config(tmp_path, _with_command_sync(enabled=False))

        result = runner.invoke(app, ["sh", "--config", str(config_path)])

        assert result.exit_code == 0
        assert "generated scripts do not support" in result.output
