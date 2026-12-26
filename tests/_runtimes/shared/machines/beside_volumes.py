"""Runs pytest on a machine, from a copy of this checkout."""

import io
import os
import shlex
import subprocess
import tarfile
import tomllib
from pathlib import Path

from tests._runtimes.shared.machines.state import PROJECT_ROOT, MachineState

_RUN_PYTEST = Path(__file__).resolve().parent / "run-pytest.sh"


def run_pytest_on(
    machine: MachineState,
    *args: str,
) -> subprocess.CompletedProcess[str]:
    """Run pytest there as the tests' user, with *args*."""
    ssh = _ssh(machine)
    arch = subprocess.run(
        [*ssh, "uname", "-m"],
        check=True,
        stdout=subprocess.PIPE,
        text=True,
    ).stdout.strip()
    subprocess.run(
        [*ssh, "rm -rf nbkp && mkdir nbkp && tar -xzf - -C nbkp"],
        input=_checkout_archive(PROJECT_ROOT),
        check=True,
    )
    # Quoted: ssh joins its arguments into one line for the shell over there.
    command = shlex.join(["bash", "-s", "--", *_pinned_uv(PROJECT_ROOT, arch), *args])
    return subprocess.run(
        [*ssh, command],
        input=_RUN_PYTEST.read_text(encoding="utf-8"),
        capture_output=True,
        check=False,
        text=True,
    )


def _ssh(machine: MachineState) -> list[str]:
    options = [
        "IdentitiesOnly=yes",
        "StrictHostKeyChecking=no",
        "UserKnownHostsFile=/dev/null",
        "LogLevel=ERROR",
    ]
    return [
        *("ssh", "-p", str(machine.port()), "-i", str(machine.key_pair[0])),
        *(part for option in options for part in ("-o", option)),
        "testuser@127.0.0.1",
    ]


def _pinned_uv(root: Path, arch: str) -> tuple[str, str]:
    """Return the URL and the SHA-256 of the uv that mise.lock pins for *arch*."""
    lock = tomllib.loads((root / "mise.lock").read_text(encoding="utf-8"))
    platform = "linux-arm64" if arch == "aarch64" else "linux-x64"
    asset = lock["tools"]["uv"][0][f"platforms.{platform}"]
    return str(asset["url"]), str(asset["checksum"]).removeprefix("sha256:")


def _checkout_archive(root: Path) -> bytes:
    """Return the files as they are in *root*, less the ones git ignores."""
    listed = subprocess.run(
        [
            *("git", "ls-files", "-z", "--deduplicate"),
            *("--cached", "--others", "--exclude-standard"),
        ],
        cwd=root,
        check=True,
        stdout=subprocess.PIPE,
    ).stdout
    archive = io.BytesIO()
    with tarfile.open(fileobj=archive, mode="w:gz") as tar:
        for name in map(os.fsdecode, listed.split(b"\0")):
            # git still lists a file that is deleted and not staged.
            if name and os.path.lexists(root / name):
                tar.add(root / name, arcname=name, recursive=False)
    return archive.getvalue()
