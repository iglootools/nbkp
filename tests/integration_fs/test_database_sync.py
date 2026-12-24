"""Integration tests: dumps of SQLite files, with the real sqlite3."""

import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path

import pytest

from nbkp.config import Config, DatabaseSyncConfig, LocalVolume, SyncEndpoint
from nbkp.syncengine.database.engine import dump


@pytest.fixture
def apps(tmp_path: Path) -> Path:
    (tmp_path / "dumps").mkdir()
    path = tmp_path / "my apps"
    path.mkdir()
    return path


def _dump(
    tmp_path: Path,
    *databases: str,
    dry_run: bool = False,
) -> subprocess.CompletedProcess[str]:
    sync = DatabaseSyncConfig(
        slug="s",
        source="apps",
        destination="dumps",
        databases=list(databases),
    )
    config = Config(
        volumes={"v": LocalVolume(slug="v", path=str(tmp_path))},
        sync_endpoints={
            "apps": SyncEndpoint(slug="apps", volume="v", subdir="my apps"),
            "dumps": SyncEndpoint(slug="dumps", volume="v", subdir="dumps"),
        },
        syncs={"s": sync},
    )
    return dump(sync, config, dry_run=dry_run, resolved_endpoints={})


def _values(path: Path) -> list[int]:
    with closing(sqlite3.connect(path)) as connection:
        return [row[0] for row in connection.execute("select a from t order by a")]


def _files(directory: Path) -> list[str]:
    return sorted(
        str(p.relative_to(directory)) for p in directory.rglob("*") if p.is_file()
    )


def test_a_database_in_use_is_dumped_whole(tmp_path: Path, apps: Path) -> None:
    """What is only in its write-ahead log, a copy of the file would miss."""
    database = apps / "it's" / "app.db"
    database.parent.mkdir()
    with closing(sqlite3.connect(database, autocommit=True)) as connection:
        connection.execute("pragma journal_mode = wal")
        connection.execute("create table t (a integer)")
        connection.execute("insert into t values (1)")
        first = _dump(tmp_path, "it's/app.db")
        connection.execute("insert into t values (2)")
        connection.execute("begin")
        connection.execute("insert into t values (3)")
        second = _dump(tmp_path, "it's/app.db")

    assert first.returncode == 0, first.stdout
    assert second.returncode == 0, second.stdout
    copy = tmp_path / "dumps" / "it's" / "app.db"
    assert _files(tmp_path / "dumps") == ["it's/app.db"]
    assert _values(copy) == [1, 2]
    assert copy.stat().st_mode & 0o777 == 0o600


def test_one_that_fails_keeps_its_last_dump_and_does_not_stop_the_others(
    tmp_path: Path,
    apps: Path,
) -> None:
    (apps / "bad.db").write_text("not a database, but long enough to look at")
    with closing(sqlite3.connect(apps / "good.db")) as connection:
        connection.execute("create table t (a integer)")
    (tmp_path / "dumps" / "bad.db").write_text("last good dump")
    # As a run that was killed leaves it.
    (tmp_path / "dumps" / ".nbkp-partial").write_text("half a dump")

    result = _dump(tmp_path, "bad.db", "missing.db", "good.db")

    assert result.returncode == 1
    assert "Not dumped:\nbad.db\nmissing.db\n" in result.stdout
    assert _files(tmp_path / "dumps") == ["bad.db", "good.db"]
    assert (tmp_path / "dumps" / "bad.db").read_text() == "last good dump"
    # sqlite3 would create it.
    assert not (apps / "missing.db").exists()


def test_dumps_that_differ_by_case_do_not_replace_each_other(
    tmp_path: Path,
    apps: Path,
) -> None:
    with closing(sqlite3.connect(apps / "app.db")) as connection:
        connection.execute("create table t (a integer)")
    result = _dump(tmp_path, "app.db", "APP.db")
    assert result.returncode == 1
    assert "APP.db is already the dump of another database" in result.stdout


def test_a_dry_run_only_lists(tmp_path: Path, apps: Path) -> None:
    result = _dump(tmp_path, "a.db", dry_run=True)
    assert result.returncode == 0
    assert result.stdout == f"would dump a.db into {tmp_path}/dumps/a.db\n"
    assert _files(tmp_path / "dumps") == []
    assert _files(apps) == []
