"""Sets up a machine with a kernel of its own as a storage host, from here."""

import subprocess
from dataclasses import dataclass

from nbkp.remote.testkit.constants import DOCKER_DIR

_POLKIT_RULES = "/etc/polkit-1/rules.d/50-nbkp.rules"


def run_step(
    command: list[str],
    *,
    stdin: str | None = None,
    quiet: bool = False,
) -> None:
    """
    Run one of the slow commands that make a machine, showing what it prints.

    With *quiet*, only the :class:`subprocess.CalledProcessError` of a failure has it.
    """
    subprocess.run(
        command,
        input=stdin,
        text=True,
        check=True,
        stdout=subprocess.PIPE if quiet else None,
        stderr=subprocess.STDOUT if quiet else None,
    )


@dataclass(frozen=True)
class RootShell:
    """Runs scripts as root on a machine."""

    command: tuple[str, ...]
    """What runs another command as root there."""
    quiet: bool = False
    """As for :func:`run_step`."""

    def run(self, script: str, *arguments: str) -> None:
        """Run a bash *script* with *arguments*."""
        self._run("bash", "-s", "--", *arguments, stdin=script)

    def write(self, path: str, content: str, mode: str = "644") -> None:
        """Write *content* to *path*."""
        write = 'cat >"$1" && chmod "$2" "$1"'
        self._run("bash", "-c", write, "bash", path, mode, stdin=content)

    def _run(self, *command: str, stdin: str) -> None:
        run_step([*self.command, *command], stdin=stdin, quiet=self.quiet)


def machine_scripts() -> dict[str, str]:
    """Return, by name, the scripts that :func:`provision_machine` uses."""
    names = (
        "provision-storage-host.sh",
        "install-veracrypt.sh",
        "install-borg.sh",
        "throwaway-disk.sh",
    )
    return {name: (DOCKER_DIR / name).read_text(encoding="utf-8") for name in names}


def provision_machine(root: RootShell, authorized_key: str, polkit_rules: str) -> None:
    """
    Set up a Debian or Ubuntu machine, any number of times.

    *authorized_key* is the public key that ``testuser`` accepts.

    Raises :class:`subprocess.CalledProcessError` when a script fails.
    """
    scripts = machine_scripts()
    root.run(scripts["provision-storage-host.sh"], authorized_key)
    root.run(scripts["install-veracrypt.sh"])
    root.run(scripts["install-borg.sh"])
    root.write("/throwaway-disk.sh", scripts["throwaway-disk.sh"], "755")
    root.write(_POLKIT_RULES, polkit_rules)
