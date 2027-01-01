"""A Forgejo server in a container, with an account of its own for each run."""

import json
import secrets
import subprocess
import time
import uuid
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import requests
from pydantic import TypeAdapter

from tests._runtime.shared.docker_images import provide_image_once

_OBJECT = TypeAdapter(dict[str, object])

_IMAGE = "nbkp-test-forgejo:latest"
_WEB_PORT = "3000"
_SSH_PORT = "22"
_START_SECONDS = 60

_SETTINGS: Mapping[str, str] = {
    "FORGEJO__security__INSTALL_LOCK": "true",
    "FORGEJO__database__DB_TYPE": "sqlite3",
    # Fewer than nbkp asks for, so that a listing has several pages.
    "FORGEJO__api__MAX_RESPONSE_ITEMS": "2",
}


@dataclass(frozen=True)
class Forgejo:
    """A running server, and its first account."""

    container: str
    url: str
    ssh_port: int
    user: str
    password: str

    def create_user(self, name: str) -> None:
        """Create another account, with the same password."""
        _docker(
            *("exec", "--user", "git", self.container, "forgejo", "admin", "user"),
            *("create", "--username", name, "--password", self.password),
            *("--email", f"{name}@example.com", "--must-change-password=false"),
        )

    def post(
        self,
        path: str,
        body: Mapping[str, str | bool | list[str]],
        *,
        user: str | None = None,
    ) -> Mapping[str, object]:
        """Create something through the API, as *user* or the first account."""
        response = requests.post(
            f"{self.url}/api/v1/{path}",
            data=json.dumps(dict(body)),
            headers={"Content-Type": "application/json"},
            auth=(user or self.user, self.password),
            timeout=30,
        )
        response.raise_for_status()
        return _OBJECT.validate_json(response.content)


@contextmanager
def open_forgejo(shared_dir: Path, worker_id: str) -> Generator[Forgejo]:
    """Start a server for as long as the block, on ports of this computer alone."""
    provide_image_once(shared_dir, worker_id, _IMAGE, Path(__file__).parent)
    name = f"nbkp-test-forgejo-{uuid.uuid4().hex[:12]}"
    ports = [f"--publish=127.0.0.1::{port}" for port in (_WEB_PORT, _SSH_PORT)]
    settings = [f"--env={key}={value}" for key, value in _SETTINGS.items()]
    try:
        _docker("run", "--detach", "--name", name, *ports, *settings, _IMAGE)
        forgejo = Forgejo(
            container=name,
            url=f"http://127.0.0.1:{_published_port(name, _WEB_PORT)}",
            ssh_port=_published_port(name, _SSH_PORT),
            user="me",
            password=secrets.token_urlsafe(16),
        )
        _wait_until_up(forgejo.url)
        forgejo.create_user(forgejo.user)
        yield forgejo
    finally:
        subprocess.run(
            ["docker", "rm", "--force", "--volumes", name],
            check=False,
            capture_output=True,
        )


def _published_port(container: str, port: str) -> int:
    return int(_docker("port", container, f"{port}/tcp").strip().rpartition(":")[2])


def _wait_until_up(url: str) -> None:
    deadline = time.monotonic() + _START_SECONDS
    while True:
        try:
            requests.get(f"{url}/api/v1/version", timeout=5).raise_for_status()
        except requests.exceptions.RequestException:
            if time.monotonic() > deadline:
                raise
            time.sleep(0.2)
        else:
            return


def _docker(*args: str) -> str:
    return subprocess.run(
        ["docker", *args],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
