"""Configurations of rclone for the tests, whose remotes are plain directories."""

import subprocess
from pathlib import Path

from nbkp.config import SyncSlug
from nbkp.syncengine.rclone.sentinel import render_sentinel

PASSWORD = "s3cret"


def write_config(path: Path, folder: str, *, encrypted: bool = True) -> None:
    """Write to *path* a configuration whose remote ``cloud`` is *folder*."""
    path.write_text(
        f"[cloud]\ntype = alias\nremote = {folder}\n",
        encoding="utf-8",
    )
    if encrypted:
        encrypt(path)


def encrypt(path: Path) -> None:
    """Encrypt the configuration at *path* with :data:`PASSWORD`."""
    subprocess.run(
        [
            *("rclone", "config", "encryption", "set", "--config", str(path)),
            *("--password-command", f"echo {PASSWORD}"),
        ],
        check=True,
        capture_output=True,
    )


def sentinel_of(sync: str) -> str:
    """Return the content of the sentinel that gives a folder to *sync*."""
    return "".join(f"{line}\n" for line in render_sentinel(SyncSlug(sync)))


def mark(folder: Path, sync: str = "s") -> None:
    """Give *folder*, created if missing, to *sync*."""
    folder.mkdir(parents=True, exist_ok=True)
    (folder / ".nbkp-dst").write_text(sentinel_of(sync), encoding="utf-8")
