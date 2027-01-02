"""
Configurations of rclone for the tests, whose remotes are directories behind a server.

nbkp refuses a remote that is a directory itself.
"""

import os
import posixpath
import secrets
import socket
import subprocess
import time
from collections.abc import Generator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

from nbkp.sentinel import Sentinel, render_sentinel

PASSWORD = "s3cret"

FOLDER_ID = UUID("91b0c5e2-4d7a-4b1e-8f36-0a2d9c7e5b14")
"""The id of a cloud folder that a test has no other one for."""


def write_config(
    path: Path,
    folder: str,
    storage: Storage,
    *,
    encrypted: bool = True,
) -> None:
    """
    Write to *path* a configuration whose remote ``cloud`` is *folder*.

    *storage* is the server that has it.
    """
    path.write_text(
        f"[cloud]\ntype = alias\nremote = {storage.address(folder)}\n{storage.section}",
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


def sentinel_of(folder_id: UUID = FOLDER_ID) -> str:
    """Return the content of the sentinel of a cloud folder with *folder_id*."""
    return f"{render_sentinel(Sentinel(id=folder_id))}\n"


def mark(folder: Path, name: str = ".nbkp-dst") -> None:
    """Write the sentinel *name* to *folder*, created if missing."""
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(sentinel_of(), encoding="utf-8")


@contextmanager
def serving_folder(protocol: str, folder: Path, *options: str) -> Generator[str]:
    """Serve *folder* with rclone, and yield the address."""
    with socket.create_server(("127.0.0.1", 0)) as free:
        port = free.getsockname()[1]
    command = ("rclone", "serve", protocol, "--addr", f"127.0.0.1:{port}", *options)
    with subprocess.Popen([*command, folder]) as server:
        for _ in range(100):
            with (
                suppress(OSError),
                socket.create_connection(("127.0.0.1", port), timeout=1),
            ):
                break
            time.sleep(0.05)
        try:
            yield f"http://127.0.0.1:{port}"
        finally:
            server.terminate()


def obscure(password: str) -> str:
    """Return *password* as a configuration of rclone holds it."""
    return subprocess.run(
        ["rclone", "obscure", password],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


@dataclass(frozen=True)
class Storage:
    """A server of the files below a directory, for rclone to reach as a service."""

    root: str
    port: int
    password: str

    @property
    def _settings(self) -> dict[str, str]:
        return {
            "host": "127.0.0.1",
            "port": str(self.port),
            "user": "me",
            "pass": obscure(self.password),
        }

    @property
    def section(self) -> str:
        """Return the section of a configuration for it, the remote ``storage``."""
        lines = "".join(f"{name} = {value}\n" for name, value in self._settings.items())
        return f"[storage]\ntype = sftp\n{lines}"

    def address(self, folder: str, *, inline: bool = False) -> str:
        """
        Return what rclone calls *folder*, a path below the directory.

        With *inline*, the address needs no configuration.
        """
        settings = ",".join(f"{name}={value}" for name, value in self._settings.items())
        remote = f":sftp,{settings}" if inline else "storage"
        return f"{remote}:/{posixpath.relpath(folder, self.root)}"


@contextmanager
def serving_storage(root: Path, cache: Path) -> Generator[Storage]:
    """Serve the files below *root* to this machine only, with a password."""
    password = secrets.token_hex(16)
    options = (
        *("--user", "me", "--pass", password),
        *("--config", os.devnull, "--cache-dir", str(cache)),
        # The tests also change the files behind its back. With 0, it never answers.
        *("--dir-cache-time", "1ms"),
    )
    with serving_folder("sftp", root, *options) as url:
        yield Storage(str(root), urlsplit(url).port or 0, password)
