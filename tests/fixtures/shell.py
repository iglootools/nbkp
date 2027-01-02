"""A runner for the scripts that nbkp sends to the host of a volume."""

import subprocess
from errno import ENOENT

from nbkp.config import Volume
from nbkp.remote.endpoints import ResolvedEndpoints


def run_shell(
    cmd: list[str],
    volume: Volume,
    resolved_endpoints: ResolvedEndpoints,
    *,
    stdin: str | None = None,
    idempotent: bool = False,
) -> subprocess.CompletedProcess[str]:
    """Run the scripts for real, on a host that has no other program."""
    del volume, resolved_endpoints, stdin, idempotent
    if cmd[0] != "sh":
        raise FileNotFoundError(ENOENT, "No such file or directory", cmd[0])
    return subprocess.run(cmd, capture_output=True, text=True, check=False)
