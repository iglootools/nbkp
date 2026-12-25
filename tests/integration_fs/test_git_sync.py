"""Integration tests: git syncs with the real git, on local directories."""

import base64
import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from datetime import UTC, datetime
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import override

import pytest
from pydantic import SecretStr

from nbkp.backup.pipeline import run_backup
from nbkp.cliwiring.runtime import Runtime
from nbkp.config import (
    Config,
    GitSyncConfig,
    LocalVolume,
    SnapshotsConfig,
    SyncEndpoint,
)
from nbkp.sync import RunOptions, SyncFailureKind, SyncResult, SyncWarningKind
from nbkp.sync.testkit.seed import create_seed_sentinels
from nbkp.syncengine.git.mirror import check_service
from nbkp.syncengine.process import run_local_process
from nbkp.syncengine.script import script_command
from nbkp.syncengine.service import ServiceState

_ENVIRON = {
    **os.environ,
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    **{f"GIT_{who}_NAME": "Me" for who in ("AUTHOR", "COMMITTER")},
    **{f"GIT_{who}_EMAIL": "me@example.com" for who in ("AUTHOR", "COMMITTER")},
}


def _git(repository: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repository), *args],
        check=True,
        capture_output=True,
        text=True,
        env=_ENVIRON,
    ).stdout.strip()


def _commit(repository: Path, message: str) -> str:
    """Commit to *repository*, made first when it is not there; return the commit."""
    if not repository.exists():
        repository.mkdir(parents=True)
        _git(repository, "init", "--quiet", "--initial-branch=main")
    _git(repository, "commit", "--quiet", "--allow-empty", "-m", message)
    return _git(repository, "rev-parse", "HEAD")


def _config(tmp_path: Path, sync: GitSyncConfig, *, hard_links: bool = False) -> Config:
    config = Config(
        volumes={"v": LocalVolume(slug="v", path=str(tmp_path / "v"))},
        sync_endpoints={
            "projects": SyncEndpoint(slug="projects", volume="v", subdir="projects"),
            "mirrors": SyncEndpoint(
                slug="mirrors",
                volume="v",
                subdir="mirrors",
                snapshots=SnapshotsConfig(engine="hard-link") if hard_links else None,
            ),
        },
        syncs={"s": sync},
    )
    (tmp_path / "v").mkdir(exist_ok=True)
    create_seed_sentinels(config)
    return config


def _run(
    config: Config,
    tmp_path: Path,
    *,
    day: int = 1,
    dry_run: bool = False,
) -> SyncResult:
    """Run *config* and return the result of its sync."""
    outcome = run_backup(
        config,
        RunOptions(
            clock=lambda: datetime(2026, 3, day, tzinfo=UTC),
            platform=sys.platform,
            resolved_endpoints={},
            dry_run=dry_run,
        ),
        Runtime(environ={"XDG_STATE_HOME": str(tmp_path / "state")}),
    )
    [result] = outcome.pipeline.results
    return result


def _from(*repositories: Path) -> GitSyncConfig:
    return GitSyncConfig(
        slug="s",
        destination="mirrors",
        repositories=[str(r) for r in repositories],
    )


def _mirror_of(repository: Path, mirrors: Path) -> Path:
    return mirrors / f"{str(repository).lstrip('/')}.git"


def test_a_mirror_follows_its_repository(tmp_path: Path) -> None:
    """Every ref does: new, deleted and rewritten ones, and the default branch."""
    repository = tmp_path / "origin"
    _commit(repository, "first")
    _git(repository, "tag", "v1")
    _git(repository, "branch", "old")
    config = _config(tmp_path, _from(repository))
    mirror = _mirror_of(repository, tmp_path / "v" / "mirrors")

    first = _run(config, tmp_path)
    assert first.success, first.output
    assert _git(mirror, "for-each-ref", "--format=%(refname)").splitlines() == [
        "refs/heads/main",
        "refs/heads/old",
        "refs/tags/v1",
    ]

    _git(repository, "commit", "--quiet", "--amend", "--allow-empty", "-m", "rewritten")
    _git(repository, "branch", "-D", "old")
    _git(repository, "branch", "-m", "main", "trunk")
    second = _run(config, tmp_path, day=2)

    assert second.success, second.output
    assert _git(mirror, "rev-parse", "HEAD") == _git(repository, "rev-parse", "trunk")
    assert _git(mirror, "symbolic-ref", "HEAD") == "refs/heads/trunk"
    assert _git(mirror, "for-each-ref", "--format=%(refname)").splitlines() == [
        "refs/heads/trunk",
        "refs/tags/v1",
    ]


def test_every_repository_below_a_source_is_mirrored(tmp_path: Path) -> None:
    sync = GitSyncConfig(slug="s", source="projects", destination="mirrors")
    config = _config(tmp_path, sync)
    projects = tmp_path / "v" / "projects"
    commit = _commit(projects / "work" / "my app", "first")
    _commit(projects / "work" / "my app" / "nested", "first")
    subprocess.run(
        ["git", "init", "--quiet", "--bare", str(projects / "bare.git")],
        check=True,
    )

    result = _run(config, tmp_path)

    assert result.success, result.output
    mirrors = tmp_path / "v" / "mirrors"
    assert sorted(str(p.relative_to(mirrors)) for p in mirrors.rglob("*.git")) == [
        "bare.git",
        "work/my app.git",
        "work/my app/nested.git",
    ]
    assert _git(mirrors / "work" / "my app.git", "rev-parse", "HEAD") == commit


@pytest.mark.parametrize(
    ("exclude", "left_out"),
    [
        ([], set()),
        (["vendor"], {"vendor/a", "work/vendor/deep/b"}),
        (["/vendor/"], {"vendor/a"}),
        (["work/vendor"], {"work/vendor/deep/b"}),
        (["*-old", "[x-z]*"], {"work/app-old", "work/app-old/nested", "zoo"}),
        (["app"], {"work/app"}),
        (["App", "wor", "ork/app", "deep/b"], set()),
        # Neither the source itself nor the .git of a working copy is a match.
        ([".*"], {".hidden/c"}),
    ],
)
def test_excluded_folders_are_left_out(
    tmp_path: Path,
    exclude: list[str],
    left_out: set[str],
) -> None:
    everything = {
        ".hidden/c",
        "vendor/a",
        "work/app",
        "work/app-old",
        "work/app-old/nested",
        "work/vendor/deep/b",
        "zoo",
    }
    sync = GitSyncConfig(
        slug="s",
        source="projects",
        destination="mirrors",
        exclude=exclude,
    )
    config = _config(tmp_path, sync)
    for repository in sorted(everything):
        _commit(tmp_path / "v" / "projects" / repository, "first")

    preview = _run(config, tmp_path, dry_run=True)
    result = _run(config, tmp_path)

    assert result.success, result.output
    mirrors = tmp_path / "v" / "mirrors"
    mirrored = {
        str(p.relative_to(mirrors)).removesuffix(".git") for p in mirrors.rglob("*.git")
    }
    assert mirrored == everything - left_out
    assert preview.output.count("would clone") == len(mirrored)


def test_a_folder_that_cannot_be_read_can_be_excluded(tmp_path: Path) -> None:
    sync = GitSyncConfig(
        slug="s",
        source="projects",
        destination="mirrors",
        exclude=["private"],
    )
    config = _config(tmp_path, sync)
    _commit(tmp_path / "v" / "projects" / "a", "first")
    private = tmp_path / "v" / "projects" / "private"
    private.mkdir(mode=0)

    try:
        with_exclude = _run(config, tmp_path)
        without = _run(
            config.model_copy(
                update={"syncs": {"s": sync.model_copy(update={"exclude": []})}},
            ),
            tmp_path,
        )
    finally:
        private.chmod(0o700)

    assert with_exclude.success, with_exclude.output
    assert not without.success


def test_a_mirror_shares_no_file_with_its_repository(tmp_path: Path) -> None:
    repository = tmp_path / "origin"
    _commit(repository, "first")
    _run(_config(tmp_path, _from(repository)), tmp_path)

    objects = _mirror_of(repository, tmp_path / "v" / "mirrors") / "objects"
    assert all(f.stat().st_nlink == 1 for f in objects.rglob("*") if f.is_file())


def test_the_others_are_mirrored_when_one_fails(tmp_path: Path) -> None:
    repository = tmp_path / "origin"
    _commit(repository, "first")
    config = _config(tmp_path, _from(tmp_path / "missing", repository))

    result = _run(config, tmp_path)

    assert result.failure is SyncFailureKind.GIT
    assert result.output.rstrip().endswith("missing.git")
    assert (_mirror_of(repository, tmp_path / "v" / "mirrors") / "HEAD").exists()


@pytest.mark.parametrize("hard_links", [False, True])
def test_the_mirror_of_a_repository_that_is_gone_stays(
    tmp_path: Path,
    *,
    hard_links: bool,
) -> None:
    sync = GitSyncConfig(slug="s", source="projects", destination="mirrors")
    config = _config(tmp_path, sync, hard_links=hard_links)
    projects = tmp_path / "v" / "projects"
    _commit(projects / "a", "first")
    commit = _commit(projects / "b", "first")
    _run(config, tmp_path)

    (projects / "b").rename(tmp_path / "elsewhere")
    result = _run(config, tmp_path, day=2)

    assert result.success, result.output
    assert [(w.kind, w.mirrors) for w in result.warnings] == [
        (SyncWarningKind.MIRROR_KEPT, ("b.git",)),
    ]
    latest = tmp_path / "v" / "mirrors" / ("latest" if hard_links else "")
    assert _git(latest / "b.git", "rev-parse", "HEAD") == commit


def test_a_hard_link_snapshot_shares_objects_and_leaves_the_older_ones_alone(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "origin"
    old = _commit(repository, "first")
    config = _config(tmp_path, _from(repository), hard_links=True)
    first = _run(config, tmp_path)

    _git(repository, "commit", "--quiet", "--amend", "--allow-empty", "-m", "rewritten")
    second = _run(config, tmp_path, day=2)

    assert first.snapshot_path is not None
    assert second.snapshot_path is not None, second.output
    before, after = (
        _mirror_of(repository, Path(p))
        for p in (first.snapshot_path, second.snapshot_path)
    )
    assert _git(before, "rev-parse", "HEAD") == old
    assert _git(after, "rev-parse", "HEAD") == _git(repository, "rev-parse", "HEAD")
    assert _git(after, "config", "remote.origin.url") == str(repository)
    _git(before, "fsck", "--strict")
    _git(after, "fsck", "--strict")
    shared = {f.stat().st_ino for f in (before / "objects").rglob("*") if f.is_file()}
    assert shared & {
        f.stat().st_ino for f in (after / "objects").rglob("*") if f.is_file()
    }


def test_a_dry_run_says_what_it_would_mirror_and_writes_nothing(tmp_path: Path) -> None:
    sync = GitSyncConfig(slug="s", source="projects", destination="mirrors")
    config = _config(tmp_path, sync)
    projects = tmp_path / "v" / "projects"
    _commit(projects / "known", "first")
    _run(config, tmp_path)
    _commit(projects / "new", "first")

    result = _run(config, tmp_path, dry_run=True)

    assert result.success, result.output
    assert "would update known.git" in result.output
    assert "into new.git" in result.output
    assert not (tmp_path / "v" / "mirrors" / "new.git").exists()


def test_stopping_it_stops_git(tmp_path: Path) -> None:
    """It would otherwise go on, and keep the drive busy when nbkp unmounts it."""
    started = tmp_path / "started"
    script = script_command(
        "nbkp.syncengine.git",
        "mirror.sh",
        *("run", str(tmp_path / "mirrors"), "", "", "git", ""),
        *("ssh://example.com/a", "a.git"),
    )
    proc = subprocess.Popen(
        script,
        env={
            **_ENVIRON,
            "GIT_SSH_COMMAND": f"echo $$ > '{started}'; exec cat >/dev/null #",
            "GIT_SSH_VARIANT": "ssh",
        },
    )
    deadline = time.monotonic() + 10
    while not (started.exists() and started.read_text().strip()):
        assert time.monotonic() < deadline, "git did not start ssh"
        time.sleep(0.05)

    proc.send_signal(signal.SIGTERM)

    assert proc.wait(timeout=10) != 0
    ssh_pid = int(started.read_text())
    while _is_running(ssh_pid):
        assert time.monotonic() < deadline + 10, "ssh still runs"
        time.sleep(0.05)


def _is_running(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    else:
        return True


class _PrivateRepositories(SimpleHTTPRequestHandler):
    """Serves the repositories of a directory to git, with the password ``s3cret``."""

    @override
    def do_GET(self) -> None:
        expected = base64.b64encode(b"git:s3cret").decode()
        if self.headers.get("Authorization") == f"Basic {expected}":
            super().do_GET()
        else:
            self.send_response(401)
            self.send_header("WWW-Authenticate", 'Basic realm="git"')
            self.send_header("Content-Length", "0")
            self.end_headers()

    @override
    def log_message(self, format: str, *args: object) -> None:
        """Stay silent."""


@pytest.fixture
def private_server(tmp_path: Path) -> Iterator[str]:
    """Serve ``<tmp_path>/served`` behind a password, and yield its URL."""
    served = tmp_path / "served"
    served.mkdir()
    handler = partial(_PrivateRepositories, directory=str(served))
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        yield f"http://127.0.0.1:{server.server_port}"
        server.shutdown()


@pytest.mark.parametrize("for_this_server", [True, False])
def test_only_the_server_it_is_for_gets_the_password(
    tmp_path: Path,
    private_server: str,
    *,
    for_this_server: bool,
) -> None:
    _commit(tmp_path / "origin", "first")
    bare = tmp_path / "served" / "a.git"
    _git(tmp_path, "clone", "--quiet", "--bare", str(tmp_path / "origin"), str(bare))
    _git(bare, "update-server-info")

    proc = run_local_process(
        script_command(
            "nbkp.syncengine.git",
            "mirror.sh",
            *("run", str(tmp_path / "mirrors"), ""),
            private_server if for_this_server else "http://127.0.0.1:1",
            *("git", ""),
            *(f"{private_server}/a.git", "a.git"),
        ),
        secrets={"NBKP_GIT_PASSWORD": SecretStr("s3cret")},
    )

    assert (proc.returncode == 0) is for_this_server, proc.stdout
    assert (tmp_path / "mirrors" / "a.git").exists() is for_this_server
    if for_this_server:
        config = (tmp_path / "mirrors" / "a.git" / "config").read_text()
        assert "s3cret" not in config


@pytest.mark.parametrize(
    ("servers", "available"),
    [
        (["http://127.0.0.1:1"], False),
        (["ssh://127.0.0.1:1"], False),
        # It answers, by refusing: the run has to report that.
        (["private"], True),
        (["http://127.0.0.1:1", "private"], True),
    ],
)
def test_it_check_service_when_a_server_answers(
    tmp_path: Path,
    private_server: str,
    servers: list[str],
    *,
    available: bool,
) -> None:
    sync = GitSyncConfig(
        slug="s",
        destination="mirrors",
        repositories=[
            f"{private_server if server == 'private' else server}/repo-{i}"
            for i, server in enumerate(servers)
        ],
    )
    answer = check_service(sync, _config(tmp_path, sync), {})
    assert (answer.state is ServiceState.READY) is available
