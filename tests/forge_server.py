"""A server that stands for a forge: its API, and git over HTTP beside it."""

import base64
import json
import subprocess
import threading
from collections.abc import Callable, Generator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import override


@dataclass(frozen=True)
class ApiAnswer:
    """What the API answers to one request."""

    body: object
    status: int = 200
    headers: Mapping[str, str] = field(default_factory=dict)


type AnswerFn = Callable[[str, str], ApiAnswer]
"""Answers a request for a path with its query, and the `Authorization` it came with."""


@dataclass(frozen=True)
class SignInToGit:
    """What git has to sign in with."""

    username: str
    password: str

    @property
    def authorization(self) -> str:
        """Return the header that git sends."""
        pair = f"{self.username}:{self.password}".encode()
        return f"Basic {base64.b64encode(pair).decode()}"


class _Handler(SimpleHTTPRequestHandler):
    """Serves the API below *api_path*, and repositories to git elsewhere."""

    def __init__(
        self,
        api_path: str,
        answer: AnswerFn,
        sign_in: SignInToGit,
        directory: str,
        *args: object,
    ) -> None:
        self._api_path = api_path
        self._answer = answer
        self._sign_in = sign_in
        super().__init__(*args, directory=directory)  # ty: ignore[invalid-argument-type]

    @override
    def do_GET(self) -> None:
        authorization = self.headers.get("Authorization", "")
        if self.path.startswith(self._api_path):
            self._send(
                self._answer(self.path.removeprefix(self._api_path), authorization),
            )
        elif authorization == self._sign_in.authorization:
            super().do_GET()
        else:
            self._send(ApiAnswer("", 401, {"WWW-Authenticate": 'Basic realm="git"'}))

    def _send(self, answer: ApiAnswer) -> None:
        body = json.dumps(answer.body).encode()
        self.send_response(answer.status)
        for name, value in answer.headers.items():
            self.send_header(name, value)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    @override
    def log_message(self, format: str, *args: object) -> None:
        """Stay silent."""


@contextmanager
def serve_forge(
    directory: Path,
    *,
    api_path: str,
    answer: AnswerFn,
    sign_in: SignInToGit,
) -> Generator[str]:
    """Serve the repositories below *directory* and the API, and yield the address."""
    handler = partial(_Handler, api_path, answer, sign_in, str(directory))
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()


def write_to(repository: Path) -> None:
    """Give a bare *repository* of :func:`create_repositories` its first commit."""
    tree, me = "4b825dc642cb6eb9a060e54bf8d69288fbee4904", "Me <me@example.com> 0 +0000"
    commit = f"tree {tree}\nauthor {me}\ncommitter {me}\n\nfirst\n"
    for args, given in (
        (["hash-object", "-t", "tree", "-w", "--stdin"], ""),
        (["hash-object", "-t", "commit", "-w", "--stdin"], commit),
    ):
        written = subprocess.run(
            ["git", "-C", str(repository), *args],
            check=True,
            capture_output=True,
            text=True,
            input=given,
        ).stdout.strip()
    branch = repository / "refs" / "heads" / "main"
    branch.write_text(f"{written}\n")
    (repository / "HEAD").write_text("ref: refs/heads/main\n")
    subprocess.run(["git", "-C", str(repository), "update-server-info"], check=True)


def create_repositories(directory: Path, *names: str) -> None:
    """Create the empty repositories *names* where :func:`serve_forge` finds them."""
    for name in names:
        repository = directory / f"{name}.git"
        subprocess.run(["git", "init", "-q", "--bare", str(repository)], check=True)
        subprocess.run(
            ["git", "-C", str(repository), "update-server-info"],
            check=True,
        )
