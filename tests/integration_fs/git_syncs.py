"""What the tests of git syncs share: repositories, and a config that mirrors them."""

import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

from nbkp.backup.pipeline import run_backup
from nbkp.cliwiring.runtime import Runtime
from nbkp.config import (
    Config,
    GitSyncConfig,
    LocalVolume,
    SnapshotsConfig,
    SyncEndpoint,
)
from nbkp.lockfile import LOCK_FILE
from nbkp.sync import RunOptions, SyncResult
from nbkp.sync.testkit.seed import create_seed_sentinels

GIT_ENVIRON = {
    **os.environ,
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    **{f"GIT_{who}_NAME": "Me" for who in ("AUTHOR", "COMMITTER")},
    **{f"GIT_{who}_EMAIL": "me@example.com" for who in ("AUTHOR", "COMMITTER")},
}


def git(repository: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repository), *args],
        check=True,
        capture_output=True,
        text=True,
        env=GIT_ENVIRON,
    ).stdout.strip()


def commit_to(repository: Path, message: str) -> str:
    """Commit to *repository*, made first when it is not there; return the commit."""
    if not repository.exists():
        repository.mkdir(parents=True)
        git(repository, "init", "--quiet", "--initial-branch=main")
    git(repository, "commit", "--quiet", "--allow-empty", "-m", message)
    return git(repository, "rev-parse", "HEAD")


def config_of(
    tmp_path: Path,
    sync: GitSyncConfig,
    *,
    hard_links: bool = False,
) -> Config:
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


def run(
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
        lock_file=tmp_path / LOCK_FILE,
    )
    [result] = outcome.pipeline.results
    return result


MIRROR_PROJECTS = GitSyncConfig(slug="s", source="projects", destination="mirrors")


def project(tmp_path: Path) -> Path:
    """Return where a repository goes for :data:`MIRROR_PROJECTS` to mirror it."""
    return tmp_path / "v" / "projects" / "origin"


def mirror_of(repository: Path, mirrors: Path) -> Path:
    return mirrors / f"{repository.name}.git"
