"""Copying the setup script to its host over SSH, for ``disks setup-auth --copy``."""

import shlex

from nbkp.disks import UdisksHost
from nbkp.remote.dispatch import VolumeCommandRunner
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.remote.errors import describe_error, ssh_connection_errors
from nbkp.remote.ssh import ssh_prefix

FILE_NAME = "nbkp-setup.sh"

# In the home directory, where nobody else can replace what root then runs.
_WRITE = f'umask 077 && cat >"$HOME/{FILE_NAME}"'


class CopyError(Exception):
    """The script could not be copied to its host."""


def copy_script(
    host: UdisksHost,
    script: str,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner,
) -> str:
    """
    Write *script* to a file on *host*, and return the command that runs it from here.

    Raises :class:`CopyError` when the host cannot be reached or refuses the file.
    """
    try:
        result = run(
            ["sh", "-c", _WRITE],
            host.reached_by,
            resolved_endpoints,
            stdin=script,
        )
    except ssh_connection_errors() as e:
        raise CopyError(describe_error(e)) from e
    if result.returncode != 0:
        raise CopyError(result.stderr.strip() or f"exit code {result.returncode}")
    match resolved_endpoints.get(host.reached_by.slug):
        case None:
            return f"sudo sh ~/{FILE_NAME}"
        case endpoint:
            # A terminal, for sudo to ask for a password.
            [ssh, *args] = ssh_prefix(endpoint.server, endpoint.proxy_chain)
            return shlex.join([ssh, "-t", *args, f"sudo sh {FILE_NAME}"])
