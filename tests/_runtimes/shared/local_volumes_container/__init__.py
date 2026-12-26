"""
Runs pytest in a container that has a btrfs and an XFS volume, for both Docker runtimes.

The tests cannot run in the storage host's container: it has neither uv nor the Python
version nbkp needs. This container has both.
"""

import subprocess
from pathlib import Path

import docker as dockerlib
from docker.types import Mount

from nbkp.remote.testkit.docker import check_docker
from tests._runtimes.shared.docker_images import provide_image

_PROJECT_ROOT = Path(__file__).resolve().parents[4]
_DOCKERFILE = "tests/_runtimes/shared/local_volumes_container/Dockerfile"
_IMAGE_TAG = "nbkp-local-volumes-test:latest"


def run_pytest_in_container(*args: str) -> subprocess.CompletedProcess[str]:
    """Run pytest in a privileged container that has the volumes."""
    check_docker()
    provide_image(_IMAGE_TAG, "--file", _DOCKERFILE, ".", cwd=_PROJECT_ROOT)
    # `uv run --frozen`, not a mise task: the image has no mise. Do not "harmonize" it
    # with the host-side tasks.
    # See "The local volumes container" in docs/guidelines/testing.md.
    command = ["uv", "run", "--frozen", "pytest", *args]
    # The checkout is mounted at /app, and root would own the cache there.
    command += ["-p", "no:cacheprovider"]
    container = dockerlib.from_env().containers.run(
        _IMAGE_TAG,
        command=command,
        volumes={
            str(_PROJECT_ROOT): {"bind": "/app", "mode": "rw"},
            **_git_mounts(_PROJECT_ROOT),
        },
        # Hides the host's .venv, a second guard after UV_PROJECT_ENVIRONMENT.
        # See "The local volumes container" in docs/guidelines/testing.md.
        mounts=[Mount(target="/app/.venv", source=None, type="volume")],
        # The venv environment variables are set in the Dockerfile, so they
        # travel with the image.
        working_dir="/app",
        privileged=True,
        detach=True,
    )
    try:
        status = container.wait(timeout=300)["StatusCode"]
        logs = container.logs().decode()
    finally:
        container.remove(force=True, v=True)
    return subprocess.CompletedProcess(command, status, stdout=logs, stderr="")


def _git_mounts(root: Path) -> dict[str, dict[str, str]]:
    """
    Return the volume that lets git work in the container when *root* is a worktree.

    uv-dynamic-versioning runs git to version the editable install. A linked worktree's
    .git is a file naming the main checkout's .git directory by its host path, outside
    the bind mount of *root*, so it is mounted too, read-only, at that same path.
    """
    common_dir = Path(
        subprocess.run(
            ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
            cwd=root,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip(),
    )
    if common_dir.is_relative_to(root):
        return {}
    return {str(common_dir): {"bind": str(common_dir), "mode": "ro"}}
