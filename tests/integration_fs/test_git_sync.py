"""Integration tests: git syncs with the real git, on local directories."""

import base64
import os
import signal
import subprocess
import threading
import time
from collections.abc import Generator, Iterator
from contextlib import contextmanager
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import override

import pytest
from pydantic import SecretStr

from nbkp.config import GitSyncConfig
from nbkp.sync import SyncFailureKind, SyncWarningKind
from nbkp.syncengine.git.mirror import check_service
from nbkp.syncengine.process import run_local_process
from nbkp.syncengine.script import script_command
from nbkp.syncengine.service import ServiceState
from tests.integration_fs.git_syncs import (
    GIT_ENVIRON,
    MIRROR_PROJECTS,
    commit_to,
    config_of,
    git,
    mirror_of,
    project,
    run,
)


def test_a_mirror_follows_its_repository(tmp_path: Path) -> None:
    """Every ref does: new, deleted and rewritten ones, and the default branch."""
    repository = project(tmp_path)
    commit_to(repository, "first")
    git(repository, "tag", "v1")
    git(repository, "branch", "old")
    config = config_of(tmp_path, MIRROR_PROJECTS)
    mirror = mirror_of(repository, tmp_path / "v" / "mirrors")

    first = run(config, tmp_path)
    assert first.success, first.output
    assert git(mirror, "for-each-ref", "--format=%(refname)").splitlines() == [
        "refs/heads/main",
        "refs/heads/old",
        "refs/tags/v1",
    ]

    git(repository, "commit", "--quiet", "--amend", "--allow-empty", "-m", "rewritten")
    git(repository, "branch", "-D", "old")
    git(repository, "branch", "-m", "main", "trunk")
    second = run(config, tmp_path, day=2)

    assert second.success, second.output
    assert git(mirror, "rev-parse", "HEAD") == git(repository, "rev-parse", "trunk")
    assert git(mirror, "symbolic-ref", "HEAD") == "refs/heads/trunk"
    assert git(mirror, "for-each-ref", "--format=%(refname)").splitlines() == [
        "refs/heads/trunk",
        "refs/tags/v1",
    ]


def test_every_repository_below_a_source_is_mirrored(tmp_path: Path) -> None:
    sync = MIRROR_PROJECTS
    config = config_of(tmp_path, sync)
    projects = tmp_path / "v" / "projects"
    commit = commit_to(projects / "work" / "my app", "first")
    commit_to(projects / "work" / "my app" / "nested", "first")
    subprocess.run(
        ["git", "init", "--quiet", "--bare", str(projects / "bare.git")],
        check=True,
    )

    result = run(config, tmp_path)

    assert result.success, result.output
    mirrors = tmp_path / "v" / "mirrors"
    assert sorted(str(p.relative_to(mirrors)) for p in mirrors.rglob("*.git")) == [
        "bare.git",
        "work/my app.git",
        "work/my app/nested.git",
    ]
    assert git(mirrors / "work" / "my app.git", "rev-parse", "HEAD") == commit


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
    config = config_of(tmp_path, sync)
    for repository in sorted(everything):
        commit_to(tmp_path / "v" / "projects" / repository, "first")

    preview = run(config, tmp_path, dry_run=True)
    result = run(config, tmp_path)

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
    config = config_of(tmp_path, sync)
    commit_to(tmp_path / "v" / "projects" / "a", "first")
    private = tmp_path / "v" / "projects" / "private"
    private.mkdir(mode=0)

    try:
        with_exclude = run(config, tmp_path)
        without = run(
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
    repository = project(tmp_path)
    commit_to(repository, "first")
    run(config_of(tmp_path, MIRROR_PROJECTS), tmp_path)

    objects = mirror_of(repository, tmp_path / "v" / "mirrors") / "objects"
    assert all(f.stat().st_nlink == 1 for f in objects.rglob("*") if f.is_file())


def test_the_others_are_mirrored_when_one_fails(tmp_path: Path) -> None:
    _serve_repository(tmp_path)
    with _serving(tmp_path / "served", SimpleHTTPRequestHandler) as server:
        sync = GitSyncConfig(
            slug="s",
            destination="mirrors",
            repositories=[f"{server}/missing.git", f"{server}/a.git"],
        )
        result = run(config_of(tmp_path, sync), tmp_path)

    assert result.failure is SyncFailureKind.GIT
    assert result.output.rstrip().endswith("127.0.0.1/missing.git")
    assert (tmp_path / "v" / "mirrors" / "127.0.0.1" / "a.git" / "HEAD").exists()


@pytest.mark.parametrize("hard_links", [False, True])
def test_the_mirror_of_a_repository_that_is_gone_stays(
    tmp_path: Path,
    *,
    hard_links: bool,
) -> None:
    sync = MIRROR_PROJECTS
    config = config_of(tmp_path, sync, hard_links=hard_links)
    projects = tmp_path / "v" / "projects"
    commit_to(projects / "a", "first")
    commit = commit_to(projects / "b", "first")
    run(config, tmp_path)

    (projects / "b").rename(tmp_path / "elsewhere")
    result = run(config, tmp_path, day=2)

    assert result.success, result.output
    assert [(w.kind, w.mirrors) for w in result.warnings] == [
        (SyncWarningKind.MIRROR_KEPT, ("b.git",)),
    ]
    latest = tmp_path / "v" / "mirrors" / ("latest" if hard_links else "")
    assert git(latest / "b.git", "rev-parse", "HEAD") == commit


def test_a_hard_link_snapshot_shares_objects_and_leaves_the_older_ones_alone(
    tmp_path: Path,
) -> None:
    repository = project(tmp_path)
    old = commit_to(repository, "first")
    config = config_of(tmp_path, MIRROR_PROJECTS, hard_links=True)
    first = run(config, tmp_path)

    git(repository, "commit", "--quiet", "--amend", "--allow-empty", "-m", "rewritten")
    second = run(config, tmp_path, day=2)

    assert first.snapshot_path is not None
    assert second.snapshot_path is not None, second.output
    before, after = (
        mirror_of(repository, Path(p))
        for p in (first.snapshot_path, second.snapshot_path)
    )
    assert git(before, "rev-parse", "HEAD") == old
    assert git(after, "rev-parse", "HEAD") == git(repository, "rev-parse", "HEAD")
    assert git(after, "config", "remote.origin.url") == f"{repository}/.git"
    git(before, "fsck", "--strict")
    git(after, "fsck", "--strict")
    shared = {f.stat().st_ino for f in (before / "objects").rglob("*") if f.is_file()}
    assert shared & {
        f.stat().st_ino for f in (after / "objects").rglob("*") if f.is_file()
    }


def test_a_dry_run_says_what_it_would_mirror_and_writes_nothing(tmp_path: Path) -> None:
    sync = MIRROR_PROJECTS
    config = config_of(tmp_path, sync)
    projects = tmp_path / "v" / "projects"
    commit_to(projects / "known", "first")
    run(config, tmp_path)
    commit_to(projects / "new", "first")

    result = run(config, tmp_path, dry_run=True)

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
        *("run", str(tmp_path / "mirrors"), "", "", "git", "lfs", ""),
        *("ssh://example.com/a", "a.git"),
    )
    proc = subprocess.Popen(
        script,
        env={
            **GIT_ENVIRON,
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


@contextmanager
def _serving(
    directory: Path,
    handler: type[SimpleHTTPRequestHandler],
) -> Generator[str]:
    """Serve *directory* with *handler*, and yield its URL."""
    directory.mkdir(exist_ok=True)
    with ThreadingHTTPServer(
        ("127.0.0.1", 0),
        partial(handler, directory=str(directory)),
    ) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        yield f"http://127.0.0.1:{server.server_port}"
        server.shutdown()


def _serve_repository(tmp_path: Path) -> None:
    """Put a repository in ``<tmp_path>/served/a.git``, as a file server needs it."""
    commit_to(tmp_path / "origin", "first")
    bare = tmp_path / "served" / "a.git"
    git(tmp_path, "clone", "--quiet", "--bare", str(tmp_path / "origin"), str(bare))
    git(bare, "update-server-info")


@pytest.fixture
def private_server(tmp_path: Path) -> Iterator[str]:
    """Serve ``<tmp_path>/served`` behind a password, and yield its URL."""
    with _serving(tmp_path / "served", _PrivateRepositories) as url:
        yield url


@pytest.mark.parametrize("for_this_server", [True, False])
def test_only_the_server_it_is_for_gets_the_password(
    tmp_path: Path,
    private_server: str,
    *,
    for_this_server: bool,
) -> None:
    _serve_repository(tmp_path)

    proc = run_local_process(
        script_command(
            "nbkp.syncengine.git",
            "mirror.sh",
            *("run", str(tmp_path / "mirrors"), ""),
            private_server if for_this_server else "http://127.0.0.1:1",
            *("git", "lfs", ""),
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
    answer = check_service(sync, config_of(tmp_path, sync), {})
    assert (answer.state is ServiceState.READY) is available
