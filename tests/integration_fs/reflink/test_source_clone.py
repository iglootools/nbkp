"""Integration tests: the clone of a source that is a whole volume, on this Mac."""

import subprocess
import sys
from pathlib import Path

import pytest

from nbkp.snapshotengine.reflink.engine import build_create_snapshot_args

_LEFT_OUT = (".nbkp-snapshots", ".Trashes")


@pytest.mark.skipif(sys.platform != "darwin", reason="clones with macOS's cp")
def test_a_clone_leaves_out_only_what_it_is_told_to(tmp_path: Path) -> None:
    source = tmp_path / "my drive"
    for directory in (*_LEFT_OUT, "photos/.Trashes", ".hidden dir"):
        (source / directory).mkdir(parents=True)
        (source / directory / "a file").write_text("text")
    (source / "-dash").touch()
    (source / "link").symlink_to("photos")
    into = tmp_path / "snap shot"
    into.mkdir()

    args = build_create_snapshot_args(
        str(source),
        str(into),
        macos=True,
        leave_out=_LEFT_OUT,
    )
    subprocess.run(args, check=True)

    assert sorted(p.name for p in into.iterdir()) == (
        sorted({p.name for p in source.iterdir()} - {*_LEFT_OUT})
    )
    assert (into / "photos/.Trashes/a file").read_text() == "text"
    assert (into / "link").is_symlink()


@pytest.mark.skipif(sys.platform != "darwin", reason="clones with macOS's cp")
def test_a_file_that_cannot_be_read_fails_the_clone(tmp_path: Path) -> None:
    source, into = tmp_path / "source", tmp_path / "into"
    (source / "secret").mkdir(parents=True)
    into.mkdir()
    (source / "secret").chmod(0o000)
    args = build_create_snapshot_args(
        str(source),
        str(into),
        macos=True,
        leave_out=_LEFT_OUT,
    )
    done = subprocess.run(args, check=False, capture_output=True, text=True)
    (source / "secret").chmod(0o700)
    assert done.returncode != 0
    assert "secret" in done.stderr
