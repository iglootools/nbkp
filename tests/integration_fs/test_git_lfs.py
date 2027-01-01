"""Integration tests: git syncs fetch the files that Git LFS keeps elsewhere."""

import base64
import json
import os
import shutil
import subprocess
import threading
from collections.abc import Iterator
from functools import partial
from hashlib import sha256
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import override

import pytest
from pydantic import SecretStr

from nbkp.config import GitSyncConfig
from nbkp.sync import SyncFailureKind, SyncWarningKind
from nbkp.syncengine.process import run_local_process
from nbkp.syncengine.script import script_command
from tests.integration_fs.git_syncs import (
    GIT_ENVIRON,
    commit_to,
    config_of,
    git,
    mirror_of,
    mirroring,
    run,
)


def _commit_file(repository: Path, content: str) -> None:
    """Commit *content* as a file that Git LFS keeps."""
    if not repository.exists():
        commit_to(repository, "first")
        git(repository, "lfs", "install", "--local")
        git(repository, "lfs", "track", "*.bin")
    (repository / "a.bin").write_text(content)
    git(repository, "add", "--all")
    git(repository, "commit", "--quiet", "-m", content)


def _object(repository: Path, content: str) -> Path:
    """Return where a bare *repository* has the LFS file with *content*."""
    oid = sha256(content.encode()).hexdigest()
    return repository / "lfs" / "objects" / oid[:2] / oid[2:4] / oid


def test_the_files_of_every_commit_are_fetched_and_shared_with_nothing(
    tmp_path: Path,
) -> None:
    """Those of a source on the same disk would be hard links if git lfs had its way."""
    repository = tmp_path / "origin"
    _commit_file(repository, "one")
    _commit_file(repository, "two")

    result = run(config_of(tmp_path, mirroring(repository)), tmp_path)

    assert result.success, result.output
    assert not result.warnings
    mirror = mirror_of(repository, tmp_path / "v" / "mirrors")
    found = [_object(mirror, content) for content in ("one", "two")]
    assert [f.read_text() for f in found] == ["one", "two"]
    assert [f.stat().st_nlink for f in found] == [1, 1]
    assert not [*mirror.glob("**/nbkp-*")]
    git(tmp_path, "clone", "--quiet", str(mirror), str(tmp_path / "restored"))
    git(tmp_path / "restored", "lfs", "install", "--local")
    git(tmp_path / "restored", "lfs", "pull")
    assert (tmp_path / "restored" / "a.bin").read_text() == "two"


def test_a_working_copy_below_a_source_has_its_files_fetched_too(
    tmp_path: Path,
) -> None:
    sync = GitSyncConfig(slug="s", source="projects", destination="mirrors")
    config = config_of(tmp_path, sync)
    _commit_file(tmp_path / "v" / "projects" / "my app", "one")

    result = run(config, tmp_path)

    assert result.success, result.output
    copied = _object(tmp_path / "v" / "mirrors" / "my app.git", "one")
    assert (copied.read_text(), copied.stat().st_nlink) == ("one", 1)


def test_an_unchanged_repository_is_not_looked_at_again(tmp_path: Path) -> None:
    repository = tmp_path / "origin"
    _commit_file(repository, "one")
    config = config_of(tmp_path, mirroring(repository))
    first = run(config, tmp_path)
    second = run(config, tmp_path, day=2)
    _commit_file(repository, "two")
    third = run(config, tmp_path, day=3)

    fetched = ["fetching the LFS files" in r.output for r in (first, second, third)]
    assert fetched == [True, False, True]
    mirror = mirror_of(repository, tmp_path / "v" / "mirrors")
    assert _object(mirror, "two").exists()


def test_a_sync_can_leave_them_out(tmp_path: Path) -> None:
    repository = tmp_path / "origin"
    _commit_file(repository, "one")
    sync = mirroring(repository).model_copy(update={"lfs": False})

    result = run(config_of(tmp_path, sync), tmp_path)

    assert result.success, result.output
    assert not (mirror_of(repository, tmp_path / "v" / "mirrors") / "lfs").exists()


def test_a_repository_without_them_needs_no_git_lfs(tmp_path: Path) -> None:
    repository = tmp_path / "origin"
    commit_to(repository, "first")
    output = _mirror_without_git_lfs(tmp_path, repository)
    assert "LFS" not in output


def test_a_host_without_git_lfs_is_told_until_it_has_it(tmp_path: Path) -> None:
    repository = tmp_path / "origin"
    _commit_file(repository, "one")
    note = "no LFS files in a.git, as git-lfs is not installed"

    assert note in _mirror_without_git_lfs(tmp_path, repository)
    assert note in _mirror_without_git_lfs(tmp_path, repository)


def _mirror_without_git_lfs(tmp_path: Path, repository: Path) -> str:
    programs = tmp_path / "programs"
    programs.mkdir(exist_ok=True)
    (programs / "git-lfs").write_text("#!/bin/sh\nexit 127\n")
    (programs / "git-lfs").chmod(0o755)
    return subprocess.run(
        _mirror_script(tmp_path, str(repository)),
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        env={**GIT_ENVIRON, "PATH": f"{programs}:{os.environ['PATH']}"},
    ).stdout


def _mirror_script(tmp_path: Path, url: str, *, server: str = "") -> list[str]:
    return script_command(
        "nbkp.syncengine.git",
        "mirror.sh",
        *("run", str(tmp_path / "mirrors"), "", server, "git", "lfs", ""),
        *(url, "a.git"),
    )


def test_hard_link_snapshots_share_them(tmp_path: Path) -> None:
    repository = tmp_path / "origin"
    _commit_file(repository, "one")
    config = config_of(tmp_path, mirroring(repository), hard_links=True)
    runs = [run(config, tmp_path)]
    _commit_file(repository, "two")
    runs += [run(config, tmp_path, day=2), run(config, tmp_path, day=3)]

    assert all(r.success for r in runs), runs[-1].output
    mirrors = [mirror_of(repository, Path(str(r.snapshot_path))) for r in runs]
    assert [_object(m, "two").exists() for m in mirrors] == [False, True, True]
    assert len({_object(m, "one").stat().st_ino for m in mirrors}) == 1
    # Shared among the three, and not with the original.
    assert _object(mirrors[0], "one").stat().st_nlink == len(mirrors)
    assert "fetching the LFS files" not in runs[2].output


def test_a_file_that_is_gone_from_the_source_is_a_warning(tmp_path: Path) -> None:
    """Failing would keep every later backup of the sync from being made."""
    repository = tmp_path / "origin"
    _commit_file(repository, "one")
    _commit_file(repository, "two")
    _object(repository / ".git", "one").unlink()
    config = config_of(tmp_path, mirroring(repository))

    results = [run(config, tmp_path), run(config, tmp_path, day=2)]

    mirror = mirror_of(repository, tmp_path / "v" / "mirrors")
    path = str(mirror.relative_to(tmp_path / "v" / "mirrors"))
    for result in results:
        assert result.success, result.output
        assert [(w.kind, w.mirrors) for w in result.warnings] == [
            (SyncWarningKind.LFS_FILES_GONE, (path,)),
        ]
    assert _object(mirror, "two").stat().st_nlink == 1


def test_any_other_problem_fails_the_sync(tmp_path: Path) -> None:
    repository = tmp_path / "origin"
    _commit_file(repository, "one")
    git(repository, "config", "--file", ".lfsconfig", "lfs.url", "http://127.0.0.1:1/")
    git(repository, "add", "--all")
    git(repository, "commit", "--quiet", "-m", "elsewhere")

    result = run(config_of(tmp_path, mirroring(repository)), tmp_path)

    assert result.failure is SyncFailureKind.GIT, result.output
    assert not result.warnings


class _LfsServer(SimpleHTTPRequestHandler):
    """Serves repositories and, from ``files/``, LFS files: password ``s3cret``."""

    @override
    def do_GET(self) -> None:
        if self._is_signed_in():
            super().do_GET()

    def do_POST(self) -> None:  # noqa: DC04 -- called by its base class
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self._is_signed_in():
            objects = [self._describe(each) for each in request["objects"]]
            body = json.dumps({"transfer": "basic", "objects": objects}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/vnd.git-lfs+json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    def _describe(self, wanted: dict[str, object]) -> dict[str, object]:
        path = f"/files/{wanted['oid']}"
        return {
            **wanted,
            **(
                {"actions": {"download": {"href": f"http://{self._host}{path}"}}}
                if Path(f"{self.directory}{path}").exists()
                else {"error": {"code": 404, "message": "Object does not exist"}}
            ),
        }

    @property
    def _host(self) -> str:
        return str(self.headers["Host"])

    def _is_signed_in(self) -> bool:
        expected = base64.b64encode(b"git:s3cret").decode()
        if self.headers.get("Authorization") == f"Basic {expected}":
            return True
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="git"')
        self.send_header("Content-Length", "0")
        self.end_headers()
        return False

    @override
    def log_message(self, format: str, *args: object) -> None:
        """Stay silent."""


@pytest.fixture
def lfs_server(tmp_path: Path) -> Iterator[str]:
    """Serve a repository with the LFS files "one" and "two", and yield the address."""
    origin, served = tmp_path / "origin", tmp_path / "served"
    _commit_file(origin, "one")
    _commit_file(origin, "two")
    (served / "files").mkdir(parents=True)
    for content in ("one", "two"):
        shutil.copy(_object(origin / ".git", content), served / "files")
    git(tmp_path, "clone", "--quiet", "--bare", str(origin), str(served / "a.git"))
    git(served / "a.git", "update-server-info")
    handler = partial(_LfsServer, directory=str(served))
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        yield f"http://127.0.0.1:{server.server_port}"
        server.shutdown()


@pytest.mark.parametrize("missing", [False, True])
def test_a_server_gets_the_password_for_them_too(
    tmp_path: Path,
    lfs_server: str,
    *,
    missing: bool,
) -> None:
    if missing:
        gone = _object(tmp_path / "origin" / ".git", "one").name
        (tmp_path / "served" / "files" / gone).unlink()

    proc = run_local_process(
        _mirror_script(tmp_path, f"{lfs_server}/a.git", server=lfs_server),
        secrets={"NBKP_GIT_PASSWORD": SecretStr("s3cret")},
    )

    assert proc.returncode == 0, proc.stdout
    mirror = tmp_path / "mirrors" / "a.git"
    assert _object(mirror, "two").read_text() == "two"
    assert _object(mirror, "one").exists() is not missing
    assert ("LFS files missing in a.git" in proc.stdout) is missing
    assert "s3cret" not in proc.stdout
    assert "s3cret" not in (mirror / "config").read_text()
