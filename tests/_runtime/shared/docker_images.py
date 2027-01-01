"""The images the Docker suites build, which CI caches between runs."""

import fcntl
import os
import subprocess
import time
from pathlib import Path

BUILD_SECONDS = list[float]()
"""How long this process took to build each image, rather than load it."""


def provide_image(tag: str, *build_args: str | Path, cwd: Path | None = None) -> None:
    """
    Build the image *tag* with `docker build`, or load it from its archive.

    `NBKP_TEST_IMAGES` names the directory of the archives. A build that finds none
    there writes one. CI caches the directory, under a key that changes with the
    files of the images. Without the variable, every run builds, from Docker's cache.
    """
    directory = os.environ.get("NBKP_TEST_IMAGES")
    archive = (
        None if directory is None else Path(directory, f"{tag.partition(':')[0]}.tar")
    )
    if archive is not None and archive.exists():
        _docker("load", "--input", archive)
    else:
        started = time.monotonic()
        # The docker command, not the SDK, whose legacy builder neither sets TARGETARCH
        # nor supports `ADD --checksum`, both of which a Dockerfile here uses.
        _docker("build", "--tag", tag, *build_args, cwd=cwd)
        if archive is not None:
            archive.parent.mkdir(parents=True, exist_ok=True)
            # Not `docker save`, which keeps the layers in gzip. Loading them and
            # starting a container took 18 s on a CI runner, against 9 s with zstd.
            output = (
                f"type=docker,dest={archive},compression=zstd,force-compression=true"
            )
            _docker("build", "--tag", tag, "--output", output, *build_args, cwd=cwd)
        BUILD_SECONDS.append(time.monotonic() - started)


def provide_image_once(
    shared_dir: Path,
    worker_id: str,
    tag: str,
    *build_args: str | Path,
) -> None:
    """
    Provide the image in the first worker, while the others wait for it.

    Concurrent builds of one tag race inside the Docker daemon ("already exists, but
    accessing it also failed"). *shared_dir* is common to the workers of this run, and
    to no other run.
    """
    if worker_id == "master":
        provide_image(tag, *build_args)
    else:
        name = tag.partition(":")[0]
        built = shared_dir / f"{name}.built"
        with (shared_dir / f"{name}.lock").open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if not built.exists():
                provide_image(tag, *build_args)
                built.touch()


def _docker(*args: str | Path, cwd: Path | None = None) -> None:
    subprocess.run(["docker", *args], cwd=cwd, check=True, stdout=subprocess.DEVNULL)
