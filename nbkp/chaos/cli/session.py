"""What the ``nbkp chaos`` commands share: the setup they work on, and its errors."""

import subprocess
from collections.abc import Generator
from contextlib import contextmanager
from importlib.util import find_spec
from pathlib import Path

import typer
from rich.console import Console
from rich.text import Text

from nbkp.chaos.output import format_setup_error
from nbkp.cliwiring.output import format_run_lock_error
from nbkp.cliwiring.runtime import Runtime
from nbkp.runlock import RunLockError
from nbkp.sync import RunOptions
lazy from nbkp.chaos.lab import Lab, LabError
lazy from nbkp.chaos.setup import SetupError, chaos_dir
lazy from nbkp.remote.testkit.errors import DockerError, SshNotReadyError


def folder_of(runtime: Runtime) -> Path:
    """Return where the setup is, or will be."""
    return chaos_dir(runtime.environ, runtime.home())


def run_options(runtime: Runtime) -> RunOptions:
    """Return the options of a plain ``nbkp run``."""
    return RunOptions(
        clock=runtime.clock,
        platform=runtime.platform,
        resolved_endpoints={},
        rsync=runtime.rsync,
    )


def load_lab(runtime: Runtime) -> Lab:
    """Return the drive of the setup."""
    return Lab.load(folder_of(runtime), run_options(runtime), runtime)


@contextmanager
def errors_reported() -> Generator[None]:
    """Print what goes wrong in the block, and exit with code 1."""
    if find_spec("docker") is None:
        _exit("This takes the 'docker' extra: uv tool install 'nbkp[docker]'")
    try:
        yield
    except SetupError as e:
        _exit(format_setup_error(e))
    except RunLockError as e:
        _exit(format_run_lock_error(e, only_mounting=False))
    except subprocess.CalledProcessError as e:
        # The end of what it printed says why.
        _exit(f"{e}\n{(e.output or '')[-2000:]}{e.stderr or ''}".strip())
    except (DockerError, SshNotReadyError, LabError) as e:
        _exit(str(e))


def _exit(message: str) -> None:
    Console(stderr=True).print(Text(message, style="red"), highlight=False)
    raise typer.Exit(1)
