"""Keeps the packages the CI runner is set up with, which CI caches between runs."""

import os
import shutil
import subprocess
import sys
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

_DOWNLOADED = Path("/var/cache/apt/archives")
"""Where apt keeps what it downloads, and install-veracrypt.sh its own package."""


@contextmanager
def cached_packages() -> Generator[None]:
    """
    Install the packages kept by an earlier run, or keep those the block downloads.

    `NBKP_TEST_PACKAGES` names their directory. With them installed, the block that sets
    up the runner finds nothing to download, not even apt's lists. CI caches the
    directory, under a key that changes with the scripts and with the runner's image,
    whose own packages these have to fit. Without the variable, nothing is kept.
    """
    directory = os.environ.get("NBKP_TEST_PACKAGES")
    kept = [] if directory is None else sorted(Path(directory).glob("*.deb"))
    if kept:
        _install(kept)
    yield
    if directory is not None and not kept:
        _keep(Path(directory))


def _install(packages: list[Path]) -> None:
    """Install *packages*. Those that apt refuses are left for the block to download."""
    # Where apt looks before it downloads. Given only their paths, it still downloads
    # those that the mirror has in the same version.
    subprocess.run(["sudo", "cp", *packages, _DOWNLOADED], check=True)
    done = subprocess.run(
        [
            *("sudo", "env", "DEBIAN_FRONTEND=noninteractive"),
            *("apt-get", "install", "-qy", "--no-install-recommends", "--no-download"),
            *packages,
        ],
        check=False,
    )
    if done.returncode != 0:
        print("The cached packages do not install.", file=sys.stderr)  # noqa: T201 -- pytest shows no warning this early


def _keep(directory: Path) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    for package in _DOWNLOADED.glob("*.deb"):
        shutil.copy(package, directory)
