"""Mirroring a list of repositories with ``git``, wherever the list comes from."""

import posixpath
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from pydantic import SecretStr

from nbkp.config import Volume
from nbkp.remote.dispatch import VolumeCommandRunner, run_on_volume
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.remote.errors import ssh_connection_errors
from nbkp.syncengine.bounded import succeeds_in_time
from nbkp.syncengine.host import run_on_host
from nbkp.syncengine.process import ProcessRunner, run_local_process
from nbkp.syncengine.script import script_command
from nbkp.syncengine.service import SERVICE_READY, ServiceAnswer, ServiceState
from nbkp.syncengine.versions import Version

_PACKAGE = "nbkp.syncengine.git"

MINIMUM_GIT_VERSION: Version = (2, 9)
"""
The first git that an empty ``credential.helper`` tells to forget the others.

An older one asks the user's own helpers first, and may sign in with their password.
"""

_PASSWORD_VARIABLE = "NBKP_GIT_PASSWORD"  # noqa: S105 -- a variable's name


@dataclass(frozen=True)
class Repository:
    """A repository to mirror."""

    url: str
    mirror_path: str
    """Where its mirror goes, below the destination."""


@dataclass(frozen=True)
class SourceDirectory:
    """A directory whose repositories are mirrored, wherever they are below it."""

    path: str
    exclude: Sequence[str] = ()
    """Patterns of the directories below it to leave out."""


@dataclass(frozen=True)
class SignIn:
    """What opens a server, and nothing else."""

    server: str
    """As a URL without a path: git gives the password to this server only."""
    username: str
    password: SecretStr


def mirror_repositories(
    what: Sequence[Repository] | SourceDirectory,
    volume: Volume,
    destination: str,
    *,
    dry_run: bool = False,
    link_dest: str | None = None,
    sign_in: SignIn | None = None,
    on_output: Callable[[str], None] | None = None,
    resolved_endpoints: ResolvedEndpoints,
    run_process: ProcessRunner = run_local_process,
) -> subprocess.CompletedProcess[str]:
    """
    Mirror *what* into the directory *destination*, on the host of *volume*.

    *what* is a list, or a directory of that host. A repository that fails does not
    keep the others from being mirrored, and the result is then a non-zero exit.
    *dry_run* only says what would be mirrored. *link_dest* is where the previous
    mirrors are, relative to *destination*, when it starts empty.
    """
    if isinstance(what, SourceDirectory):
        source, rest = what.path, [*what.exclude]
    else:
        source = ""
        rest = [arg for each in what for arg in (each.url, each.mirror_path)]
    return run_on_host(
        script_command(
            _PACKAGE,
            "mirror.sh",
            "preview" if dry_run else "run",
            destination,
            posixpath.normpath(posixpath.join(destination, link_dest))
            if link_dest is not None
            else "",
            sign_in.server if sign_in is not None else "",
            sign_in.username if sign_in is not None else "",
            source,
            *rest,
        ),
        volume,
        on_output=on_output,
        resolved_endpoints=resolved_endpoints,
        secrets=({_PASSWORD_VARIABLE: sign_in.password} if sign_in is not None else {}),
        run_process=run_process,
    )


# As mirror.sh words it, in lines of their own.
_KEPT_PREFIX = "kept "
_KEPT_SUFFIX = ", which the sync no longer mirrors"


def kept_mirrors(output: str) -> tuple[str, ...]:
    """Return the mirrors :func:`mirror_repositories` says in *output* it only kept."""
    return tuple(
        line.removeprefix(_KEPT_PREFIX).removesuffix(_KEPT_SUFFIX)
        for line in output.splitlines()
        if line.startswith(_KEPT_PREFIX) and line.endswith(_KEPT_SUFFIX)
    )


def a_server_answers(
    urls: Sequence[str],
    volume: Volume,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner = run_on_volume,
) -> bool:
    """
    Return whether the server of one of *urls* answers, as seen from *volume*'s host.

    A refusal is an answer: it is for the run to report.
    """
    return succeeds_in_time(
        script_command(_PACKAGE, "reachable.sh", *urls),
        volume,
        resolved_endpoints,
        run=run,
    )


# As signs_in.sh exits.
_NO_ANSWER_EXIT_CODE = 3


def check_ssh_sign_in(
    url: str,
    volume: Volume,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner = run_on_volume,
) -> ServiceAnswer:
    """
    Return whether the server of *url* takes the SSH key of *volume*'s host.

    The key must work without a prompt, as it must for a run. The repository need not
    exist.
    """
    try:
        result = run(
            script_command(_PACKAGE, "signs_in.sh", url),
            volume,
            resolved_endpoints,
            idempotent=True,
        )
    except ssh_connection_errors():
        return ServiceAnswer(ServiceState.NO_ANSWER)
    match result.returncode:
        case 0:
            return SERVICE_READY
        case code if code == _NO_ANSWER_EXIT_CODE:
            return ServiceAnswer(ServiceState.NO_ANSWER)
        case _:
            return ServiceAnswer(ServiceState.REFUSED, result.stdout.strip())
