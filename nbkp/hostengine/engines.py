"""What the callers ask of a host, whichever its engine."""

from collections.abc import Sequence

from nbkp.hostengine.engine import HostEngine
from nbkp.hostengine.wsl import WSL

_ENGINES = (WSL,)


def _keeps_no_permissions_script(engines: Sequence[HostEngine]) -> str:
    cases = " ".join(
        f"{engine.kernel_release}) {engine.keeps_no_permissions};;"
        for engine in engines
    )
    return f'case "$(uname -r)" in {cases} *) false;; esac'


KEEPS_NO_PERMISSIONS_SCRIPT = _keeps_no_permissions_script(_ENGINES)
"""
Shell script run on a host as ``sh -c <script> sh <path>``.

It exits with 0 when the host has an engine, which is sure that the filesystem at *path*
keeps no permissions. The host finds its engine itself, so that a script generated on
another machine does the same.
"""
