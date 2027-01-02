"""A runner for the scripts that nbkp sends to the host of a volume."""

import subprocess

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
    """Run the scripts for real, and nothing else."""
    del volume, resolved_endpoints, stdin, idempotent
    assert cmd[0] == "sh"
    return subprocess.run(cmd, capture_output=True, text=True, check=False)
