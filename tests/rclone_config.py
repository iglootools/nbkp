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


def sentinel_of(*syncs: str) -> str:
    """Return the content of the sentinel that gives a folder to *syncs*."""
    return "".join(f"{line}\n" for line in render_sentinel(map(SyncSlug, syncs)))


def mark(folder: Path, *syncs: str) -> None:
    """Give *folder*, created if missing, to *syncs*, or to ``s``."""
    folder.mkdir(parents=True, exist_ok=True)
    (folder / ".nbkp-dst").write_text(sentinel_of(*(syncs or ("s",))), encoding="utf-8")
