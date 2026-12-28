"""Writing to ``disks.yaml``, which a person wrote and keeps editing."""

import shutil
from collections.abc import Callable
from pathlib import Path

from nbkp.config import DISKS_FILE
from nbkp.yamledit import YamlEditError


class DisksFileError(Exception):
    """The file cannot be written, and is as it was."""


def rewrite_disks_file(directory: Path, edit: Callable[[str], str]) -> Path:
    """
    Replace what ``disks.yaml`` holds by what *edit* makes of it, and return its path.

    Raises :class:`DisksFileError`.
    """
    # Resolved, as the config is often a link into a repository of dotfiles.
    path = (directory / DISKS_FILE).resolve()
    try:
        after = edit(path.read_bytes().decode())
        written = path.with_name(f"{path.name}.nbkp")
        written.write_bytes(after.encode())
        shutil.copymode(path, written)
        written.replace(path)
    except (OSError, UnicodeDecodeError, YamlEditError) as e:
        message = f"{path}: {e}"
        raise DisksFileError(message) from e
    return path
