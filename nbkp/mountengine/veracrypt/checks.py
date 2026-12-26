"""What VeraCrypt needs to be on a Mac to open volumes for nbkp."""

import re
import shutil

from nbkp.config import Volume
from nbkp.mountengine.capabilities import MountToolCapabilities
from nbkp.mountengine.macos import RunFn, bind_run, probe_macos_tools
from nbkp.remote.dispatch import VolumeCommandRunner, WhichFn, run_on_volume
from nbkp.remote.endpoints import ResolvedEndpoints

_APP = "/Applications/VeraCrypt.app/Contents"

VERACRYPT = f"{_APP}/MacOS/VeraCrypt"
"""Its full path: a scheduled run does not have the directory of its link in PATH."""

OLDEST_SUPPORTED_VERACRYPT = "1.26.31"
"""The first version whose commands were tried with nbkp."""

# Where the installer of FUSE-T puts it, and where VeraCrypt looks for it.
_FUSE_T = "/usr/local/lib/libfuse-t.dylib"


def probe_veracrypt_tools(
    volume: Volume,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner = run_on_volume,
    which: WhichFn = shutil.which,
) -> MountToolCapabilities:
    """
    Return whether this Mac can open VeraCrypt volumes.

    VeraCrypt is looked at but not started: without its FUSE library, it cannot.
    """
    macos = probe_macos_tools(volume, resolved_endpoints, run=run, which=which)
    if macos.has_diskutil is False:
        return macos
    limited = bind_run(volume, resolved_endpoints, run)
    if not _succeeds(["test", "-x", VERACRYPT], limited):
        return macos.model_copy(update={"has_veracrypt": False})
    version = limited(
        [
            *("plutil", "-extract", "CFBundleShortVersionString", "raw"),
            f"{_APP}/Info.plist",
        ],
    )
    found = version.stdout.strip() if version.returncode == 0 else ""
    return macos.model_copy(
        update={
            "has_veracrypt": True,
            "veracrypt_uses_fuse_t": (
                _succeeds(["grep", "-q", "libfuse-t", VERACRYPT], limited)
                and _succeeds(["test", "-e", _FUSE_T], limited)
            ),
            "veracrypt_version": found or None,
            "veracrypt_supported": (
                _numbers(found) >= _numbers(OLDEST_SUPPORTED_VERACRYPT)
                if _numbers(found)
                else None
            ),
        },
    )


def _succeeds(cmd: list[str], run: RunFn) -> bool:
    return run(cmd).returncode == 0


def _numbers(version: str) -> tuple[int, ...]:
    return tuple(int(number) for number in re.findall(r"\d+", version))
