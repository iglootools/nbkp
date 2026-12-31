"""The virtual machines of the tests and of Colima, and the images they start from."""

import json
import os
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from iglootools.api import disk_usage

from iglootools_nbkp.computer.found import Found, FoundKind, KeepReason
from nbkp.remote.testkit.lima import UBUNTU
from tests._runtimes.machine.vms import VM_PREFIX
from tests._runtimes.shared.machines.state import STATES_DIR

type RunFn = Callable[[Sequence[str]], str]
"""Runs a command and returns its output, raising CalledProcessError if it fails."""

# How docs/setup-development-environment.md names it, and the name of an experiment.
_COLIMA_MACHINES = ("nbkp", "nbkp-systemd")


def run_command(command: Sequence[str]) -> str:
    """Run *command*; its errors are in the CalledProcessError it raises."""
    return subprocess.run(
        command,
        check=True,
        capture_output=True,
        text=True,
        timeout=300,
    ).stdout


@dataclass(frozen=True)
class Machine:
    """A virtual machine, as `limactl list` or `colima list` gives it."""

    name: str
    is_running: bool


def list_machines(tool: str, *, run: RunFn = run_command) -> list[Machine]:
    """
    List the machines of *tool*, `limactl` or `colima`.

    Raises FileNotFoundError without the tool, and CalledProcessError when it fails.
    """
    # One JSON object per line, and none without a machine.
    return [
        # A status that is neither, such as Broken, runs nothing.
        Machine(listed["name"], listed["status"] == "Running")
        for listed in map(json.loads, run([tool, "list", "--json"]).splitlines())
    ]


@dataclass(frozen=True)
class MachineDirs:
    """Where Lima and Colima keep their machines and downloads on this computer."""

    lima: Path
    lima_cache: Path
    colima: Path
    colima_cache: Path


def resolve_machine_dirs(
    environ: dict[str, str] | os._Environ[str],
    home: Path,
    platform: str = sys.platform,
) -> MachineDirs:
    """Return the directories Lima and Colima use, by default or as *environ* says."""
    caches = (
        home / "Library" / "Caches"
        if platform == "darwin"
        else Path(environ.get("XDG_CACHE_HOME") or home / ".cache")
    )
    return MachineDirs(
        lima=Path(environ.get("LIMA_HOME") or home / ".lima"),
        lima_cache=caches / "lima",
        colima=Path(environ.get("COLIMA_HOME") or home / ".colima"),
        colima_cache=caches / "colima",
    )


def classify_test_machines(
    machines: Sequence[Machine],
    dirs: MachineDirs,
    checkouts: Sequence[Path],
) -> list[Found]:
    """
    Return the VMs of the tests, what *checkouts* know of them, and their Ubuntu.

    What a checkout knows of a VM is a key and a port, which are of no use without it.
    """
    ours = [m for m in machines if m.name.startswith(VM_PREFIX)]
    running = {m.name for m in ours if m.is_running}
    keep_download = KeepReason.SHARED if len(ours) < len(machines) else None
    return [
        *(
            _found_machine(FoundKind.TEST_MACHINE, machine, [dirs.lima / machine.name])
            for machine in ours
        ),
        *(
            Found(FoundKind.TEST_MACHINE_STATE, str(state), disk_usage(state))
            for checkout in checkouts
            for state in sorted((checkout / STATES_DIR).glob("*"))
            if f"{VM_PREFIX}{state.name}" not in running
        ),
        *(
            Found(FoundKind.DOWNLOAD, str(path), disk_usage(path), keep_download)
            for path in _find_ubuntu_downloads(dirs.lima_cache)
        ),
    ]


def _found_machine(kind: FoundKind, machine: Machine, paths: list[Path]) -> Found:
    return Found(
        kind,
        machine.name,
        sum(map(disk_usage, paths)),
        KeepReason.RUNNING if machine.is_running else None,
    )


def _find_ubuntu_downloads(lima_cache: Path) -> list[Path]:
    """Return the directories of Lima's cache that hold the Ubuntu of the tests."""
    return [
        url.parent
        for url in sorted((lima_cache / "download" / "by-url-sha256").glob("*/url"))
        if f"/{UBUNTU}-server-cloudimg-" in url.read_text(encoding="utf-8")
    ]


def classify_colima_machines(
    machines: Sequence[Machine],
    dirs: MachineDirs,
) -> list[Found]:
    """Return nbkp's Colima machines, and Colima's downloads if no other has a use."""
    ours = [m for m in machines if m.name in _COLIMA_MACHINES]
    downloads = dirs.colima_cache / "caches"
    lima_dirs = (dirs.colima / "_lima", dirs.colima / "_lima" / "_disks")
    return [
        *(
            _found_machine(
                FoundKind.COLIMA_MACHINE,
                machine,
                # The disk with the images is apart from the machine's own.
                [directory / f"colima-{machine.name}" for directory in lima_dirs],
            )
            for machine in ours
        ),
        *(
            [
                Found(
                    FoundKind.DOWNLOAD,
                    str(downloads),
                    disk_usage(downloads),
                    KeepReason.SHARED if len(ours) < len(machines) else None,
                ),
            ]
            if downloads.is_dir()
            else []
        ),
    ]


def delete_test_machine(name: str, *, run: RunFn = run_command) -> None:
    """Delete a VM of the tests; Lima refuses, without --force, if it runs."""
    run(["limactl", "delete", "--tty=false", name])


def delete_colima_machine(name: str, *, run: RunFn = run_command) -> None:
    """Delete a Colima machine and its images, unless it was started meanwhile."""
    # `colima delete` would stop it first, and --force only means not to ask.
    if Machine(name, is_running=False) in list_machines("colima", run=run):
        run(["colima", "delete", name, "--data", "--force"])
