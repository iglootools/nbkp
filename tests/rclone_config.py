"""Configurations of rclone for the tests, whose remotes are plain directories."""

import subprocess
from pathlib import Path

PASSWORD = "s3cret"


def write_config(path: Path, folder: str, *, encrypted: bool = True) -> None:
    """Write to *path* a configuration whose remote ``cloud`` is *folder*."""
    path.write_text(
        f"[cloud]\ntype = alias\nremote = {folder}\n",
        encoding="utf-8",
    )
    if encrypted:
        subprocess.run(
            [
                *("rclone", "config", "encryption", "set", "--config", str(path)),
                *("--password-command", f"echo {PASSWORD}"),
            ],
            check=True,
            capture_output=True,
        )
