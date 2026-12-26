"""Which hosts are sure that a filesystem keeps no permissions."""

import os
import subprocess
from pathlib import Path

import pytest

from nbkp.hostengine.engines import KEEPS_NO_PERMISSIONS_SCRIPT

_WSL = "6.18.58.1-microsoft-standard-WSL2"
# What findmnt prints in WSL2 on windows-latest, with kernel 6.18.
_REST = "symlinkroot=/mnt/,cache=0x5,access=client,msize=65536,trans=fd,rfd=6,wfd=6"
_DRIVE = rf"9p rw,noatime,aname=drvfs;path=C:\x5c;uid=1000;gid=1000;{_REST}"
_DRIVE_WITH_METADATA = _DRIVE.replace("symlinkroot", "metadata;symlinkroot")


@pytest.mark.parametrize(
    ("mount", "keeps_none"),
    [
        (_DRIVE, True),
        (_DRIVE_WITH_METADATA, False),
        # Another 9p share: the drivers that WSL2 shares, or a VM's directory.
        ("9p ro,nosuid,aname=drivers;fmask=222;dmask=222,cache=0x5", False),
        ("9p rw,trans=virtio,version=9p2000.L", False),
        ("ext4 rw,relatime", False),
        ("fuseblk rw,user_id=0,allow_other", False),
        # findmnt fails, or is not there.
        (None, False),
    ],
)
def test_wsl_recognizes_only_a_windows_drive_without_metadata(
    tmp_path: Path,
    mount: str | None,
    *,
    keeps_none: bool,
) -> None:
    assert _keeps_none(tmp_path, _WSL, mount) is keeps_none


@pytest.mark.parametrize(
    "kernel_release",
    ["6.8.0-51-generic", "6.8.0-1020-azure", "27.3.0", "4.4.302+"],
)
def test_no_other_host_is_sure(tmp_path: Path, kernel_release: str) -> None:
    """Not even of a mount that looks the same."""
    assert not _keeps_none(tmp_path, kernel_release, _DRIVE)


def _keeps_none(tmp_path: Path, kernel_release: str, mount: str | None) -> bool:
    """Run the script on a host with this kernel, and a mount if it finds one."""
    _program(tmp_path / "uname", f"echo {kernel_release}")
    findmnt = "exit 1" if mount is None else f"printf '%s\\n' '{mount}'"
    _program(tmp_path / "findmnt", findmnt)
    result = subprocess.run(
        ["sh", "-c", KEEPS_NO_PERMISSIONS_SCRIPT, "sh", "/mnt/c/Backups"],
        check=False,
        env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"},
    )
    return result.returncode == 0


def _program(path: Path, body: str) -> None:
    path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
    path.chmod(0o755)
