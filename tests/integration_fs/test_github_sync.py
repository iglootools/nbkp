"""Integration tests: GitHub syncs against a server that speaks its API and git."""

import base64
import json
import subprocess
import threading
from collections.abc import Callable, Iterator, Mapping
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Literal, override
from urllib.parse import urlsplit

import pytest
from pydantic import SecretStr

from nbkp.config import (
    Config,
    GithubService,
    GithubSyncConfig,
    LocalVolume,
    RemoteVolume,
    SshEndpoint,
    SyncEndpoint,
    SyncSlug,
)
from nbkp.syncengine.forge.mirroring import (
    ForgeListingError,
    check_service,
    find_token,
    mirror_accounts,
)
from nbkp.syncengine.process import (
    NO_FILES,
    NO_SECRETS,
    Secrets,
    SentFiles,
    StopMethod,
    run_local_process,
)
from nbkp.syncengine.service import ServiceAnswer, ServiceState

_TOKEN = "s3cret"


class _Github:
    """A GitHub where ``me`` signs in, with an organization and another user."""

    def __init__(self) -> None:
        self.url = ""
        self.status = 200

    def answer(self, path: str, *, signed_in: bool) -> object:
        """Return the body for *path* of the API, or ``None`` for one it lacks."""

        def account(login: str, kind: str) -> Mapping[str, object]:
            return {"login": login, "type": kind, "url": f"{self.url}/api/v3/{login}"}

        def repository(name: str, *, fork: bool = False) -> Mapping[str, object]:
            return {"full_name": name, "fork": fork, "url": f"{self.url}/api/v3/{name}"}

        private = [repository("org/private")] if signed_in else []
        return {
            "/rate_limit": {"resources": {}},
            **({"/user": account("Me", "User")} if signed_in else {}),
            "/user/repos": [repository("Me/mine"), repository("Me/fork", fork=True)],
            "/users/me": account("Me", "User"),
            "/users/org": account("org", "Organization"),
            "/orgs/org": account("org", "Organization"),
            "/users/someone": account("someone", "User"),
            "/Me/repos": [repository("Me/public-only")],
            "/users/Me/repos": [repository("Me/public-only")],
            "/someone/repos": [repository("someone/theirs")],
            "/org/repos": [repository("org/public"), *private],
        }.get(path)


class _Handler(SimpleHTTPRequestHandler):
    """Serves the API under ``/api/v3``, and repositories to git elsewhere."""

    def __init__(self, github: _Github, directory: str, *args: object) -> None:
        self._github = github
        super().__init__(*args, directory=directory)  # ty: ignore[invalid-argument-type]

    @override
    def do_GET(self) -> None:
        url = urlsplit(self.path)
        authorization = self.headers.get("Authorization", "")
        if url.path.startswith("/api/v3"):
            path = url.path.removeprefix("/api/v3")
            self._api(path, authorization)
        elif authorization == f"Basic {_basic(_TOKEN)}":
            super().do_GET()
        else:
            self._send(401, b"", {"WWW-Authenticate": 'Basic realm="git"'})

    def _api(self, path: str, authorization: str) -> None:
        signed_in = authorization == f"token {_TOKEN}"
        body = self._github.answer(path, signed_in=signed_in)
        if self._github.status != 200:
            status, body = self._github.status, {"message": "Out of order"}
        elif authorization and not signed_in:
            status, body = 401, {"message": "Bad credentials"}
        elif body is None:
            status, body = 404, {"message": "Not Found"}
        else:
            status = 200
        self._send(
            status,
            json.dumps(body).encode(),
            {"Content-Type": "application/json"},
        )

    def _send(self, status: int, body: bytes, headers: Mapping[str, str]) -> None:
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    @override
    def log_message(self, format: str, *args: object) -> None:
        """Stay silent."""


def _basic(token: str) -> str:
    return base64.b64encode(f"x-access-token:{token}".encode()).decode()


@pytest.fixture
def github(tmp_path: Path) -> Iterator[_Github]:
    served = tmp_path / "served"
    served.mkdir()
    fake = _Github()
    handler = partial(_Handler, fake, str(served))
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        fake.url = f"http://127.0.0.1:{server.server_port}"
        threading.Thread(target=server.serve_forever, daemon=True).start()
        yield fake
        server.shutdown()


def _serve(tmp_path: Path, *names: str) -> None:
    """Create the repositories *names* where the fake server looks for them."""
    for name in names:
        repository = tmp_path / "served" / f"{name}.git"
        subprocess.run(["git", "init", "-q", "--bare", str(repository)], check=True)
        subprocess.run(
            ["git", "-C", str(repository), "update-server-info"],
            check=True,
        )


def _config(
    tmp_path: Path,
    github: _Github,
    sync: GithubSyncConfig,
    *,
    token: bool = True,
) -> Config:
    """Return *sync* over the fake server, whose plain http a real config refuses."""
    service = GithubService(
        slug="hub",
        type="github",
        credential_id="t" if token else None,
    ).model_copy(update={"url": github.url})
    (tmp_path / "v").mkdir(exist_ok=True)
    return Config(
        volumes={"v": LocalVolume(slug="v", path=str(tmp_path / "v"))},
        services={"hub": GithubService(slug="hub", type="github", credential_id="t")},
        sync_endpoints={"mirrors": SyncEndpoint(slug="mirrors", volume="v")},
        syncs={"s": sync},
    ).model_copy(update={"services": {"hub": service}})


def _sync(
    *owners: str,
    exclude: tuple[str, ...] = (),
    forks: bool = True,
    protocol: Literal["ssh", "https"] = "https",
) -> GithubSyncConfig:
    return GithubSyncConfig(
        slug="s",
        service="hub",
        destination="mirrors",
        owners=list(owners),
        exclude=list(exclude),
        forks=forks,
        protocol=protocol,
    )


def _preview(config: Config) -> list[str]:
    """Return the repositories a dry run would mirror."""
    sync = config.syncs[SyncSlug("s")]
    assert isinstance(sync, GithubSyncConfig)
    result = mirror_accounts(
        sync,
        config,
        dry_run=True,
        resolved_endpoints={},
        credential_fn=lambda _: SecretStr(_TOKEN),
    )
    assert result.returncode == 0, result.stdout
    prefix = "would clone "
    return [
        line.split()[2].partition("/api")[0].split("/", 3)[3].removesuffix(".git")
        for line in result.stdout.splitlines()
        if line.startswith(prefix)
    ]


@pytest.mark.parametrize(
    ("sync", "token", "expected"),
    [
        (_sync(), True, ["Me/fork", "Me/mine"]),
        (_sync(forks=False), True, ["Me/mine"]),
        # One's own private repositories are not in the listing of a user.
        (_sync("me"), True, ["Me/fork", "Me/mine"]),
        (
            _sync("org", "someone"),
            True,
            ["org/private", "org/public", "someone/theirs"],
        ),
        (_sync("org"), False, ["org/public"]),
        (_sync("org", exclude=("PRIV*",)), True, ["org/public"]),
        (_sync("org", "me", exclude=("org/*",)), True, ["Me/fork", "Me/mine"]),
    ],
)
def test_it_mirrors_what_the_token_can_see(
    tmp_path: Path,
    github: _Github,
    sync: GithubSyncConfig,
    expected: list[str],
    *,
    token: bool,
) -> None:
    assert _preview(_config(tmp_path, github, sync, token=token)) == expected


@pytest.mark.parametrize(
    ("layout", "expected"),
    [("nested", "127.0.0.1/Me/mine.git"), ("flat", "mine.git")],
)
def test_the_layout_decides_where_a_mirror_goes(
    tmp_path: Path,
    github: _Github,
    layout: Literal["nested", "flat"],
    expected: str,
) -> None:
    _serve(tmp_path, "Me/mine")
    sync = _sync("me", forks=False).model_copy(update={"layout": layout})

    result = mirror_accounts(
        sync,
        _config(tmp_path, github, sync),
        resolved_endpoints={},
        credential_fn=lambda _: SecretStr(_TOKEN),
    )

    assert result.returncode == 0, result.stdout
    mirrors = [str(p.relative_to(tmp_path / "v")) for p in tmp_path.glob("v/**/*.git")]
    assert mirrors == [expected]


def test_a_service_without_a_credential_uses_the_token_of_gh(
    tmp_path: Path,
    github: _Github,
) -> None:
    sync = _sync("org")
    config = _config(tmp_path, github, sync, token=False)
    listed = mirror_accounts(
        sync,
        config,
        dry_run=True,
        resolved_endpoints={},
        environ={"GH_ENTERPRISE_TOKEN": _TOKEN},
    )
    assert "org/private" in listed.stdout

    answer = check_service(
        sync,
        config,
        {},
        credential_fn=None,
        environ={"GH_ENTERPRISE_TOKEN": "expired"},
    )
    assert answer.state is ServiceState.REFUSED


@pytest.mark.parametrize(
    ("protocol", "allow_remote", "expected"),
    [
        ("https", False, None),
        ("https", True, SecretStr(_TOKEN)),
        ("ssh", False, SecretStr(_TOKEN)),
    ],
)
def test_the_token_of_gh_reaches_a_remote_host_only_when_allowed(
    protocol: Literal["ssh", "https"],
    expected: SecretStr | None,
    *,
    allow_remote: bool,
) -> None:
    sync = _sync("org", protocol=protocol).model_copy(
        update={"allow_remote": allow_remote},
    )
    config = Config(
        ssh_endpoints={"nas": SshEndpoint(slug="nas", host="nas")},
        volumes={"v": RemoteVolume(slug="v", ssh_endpoint="nas", path="/v")},
        services={"hub": GithubService(slug="hub", type="github")},
        sync_endpoints={"mirrors": SyncEndpoint(slug="mirrors", volume="v")},
        syncs={"s": sync},
    )
    signed_in = partial(subprocess.CompletedProcess[str], returncode=0, stdout=_TOKEN)
    assert find_token(sync, config, None, {"GH_TOKEN": _TOKEN}, signed_in) == expected
    assert find_token(sync, config, None, {}, signed_in) == expected


def test_private_repositories_are_mirrored_with_the_token(
    tmp_path: Path,
    github: _Github,
) -> None:
    _serve(tmp_path, "Me/mine", "Me/fork")
    sync = _sync()
    config = _config(tmp_path, github, sync)

    result = mirror_accounts(
        sync,
        config,
        resolved_endpoints={},
        credential_fn=lambda _: SecretStr(_TOKEN),
    )

    assert result.returncode == 0, result.stdout
    assert _TOKEN not in result.stdout
    mirrors = tmp_path / "v" / "127.0.0.1" / "Me"
    assert sorted(mirror.name for mirror in mirrors.iterdir()) == [
        "fork.git",
        "mine.git",
    ]
    assert _TOKEN not in (mirrors / "mine.git" / "config").read_text()


def _ssh(tmp_path: Path, script: str) -> str:
    """Return the command of an ``ssh`` that runs *script* instead of connecting."""
    ssh = tmp_path / "ssh"
    ssh.write_text(f"#!/bin/sh\n{script}\n")
    ssh.chmod(0o755)
    return str(ssh)


def test_over_ssh_git_gets_no_token(tmp_path: Path, github: _Github) -> None:
    _serve(tmp_path, "Me/mine", "Me/fork")
    sync = _sync(protocol="ssh")
    config = _config(tmp_path, github, sync)
    # What git asks ssh to run comes last: a program and the path of the repository.
    ssh = _ssh(
        tmp_path,
        f'for last; do :; done; cd "{tmp_path / "served"}" && eval "$last"',
    )
    given: list[Secrets] = []

    def run_process(
        cmd: list[str],
        on_output: Callable[[str], None] | None,
        *,
        stop: StopMethod,
        secrets: Secrets = NO_SECRETS,
        files: SentFiles = NO_FILES,
    ) -> subprocess.CompletedProcess[str]:
        given.append(secrets)
        return run_local_process(
            ["env", f"GIT_SSH_COMMAND={ssh}", *cmd],
            on_output,
            stop=stop,
            secrets=secrets,
            files=files,
        )

    result = mirror_accounts(
        sync,
        config,
        resolved_endpoints={},
        credential_fn=lambda _: SecretStr(_TOKEN),
        run_process=run_process,
    )

    assert result.returncode == 0, result.stdout
    assert given == [NO_SECRETS]
    mirror = tmp_path / "v" / "127.0.0.1" / "Me" / "mine.git"
    assert "git@127.0.0.1:Me/mine.git" in (mirror / "config").read_text()


@pytest.mark.parametrize(
    ("said", "expected"),
    [
        ("ERROR: Repository not found.", ServiceAnswer()),
        (
            "git@github.com: Permission denied (publickey).",
            ServiceAnswer(
                ServiceState.REFUSED,
                "git@github.com: Permission denied (publickey).",
            ),
        ),
        (
            "No ED25519 host key is known.\nHost key verification failed.",
            ServiceAnswer(ServiceState.REFUSED, "Host key verification failed."),
        ),
        (
            "ssh: connect to host github.com port 22: Operation timed out",
            ServiceAnswer(ServiceState.NO_ANSWER),
        ),
        (
            "ssh: Could not resolve hostname github.com: nodename nor servname",
            ServiceAnswer(ServiceState.NO_ANSWER),
        ),
    ],
)
def test_preflight_tries_the_ssh_key(
    tmp_path: Path,
    github: _Github,
    said: str,
    expected: ServiceAnswer,
) -> None:
    sync = _sync(protocol="ssh")
    ssh = _ssh(tmp_path, f"echo '{said}' >&2; exit 255")

    def run(
        cmd: list[str],
        *_args: object,
        **_kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["env", f"GIT_SSH_COMMAND={ssh}", *cmd],
            check=False,
            capture_output=True,
            text=True,
        )

    answer = check_service(
        sync,
        _config(tmp_path, github, sync),
        {},
        credential_fn=lambda _: SecretStr(_TOKEN),
        run=run,
    )
    assert answer == expected


@pytest.mark.parametrize("sync", [_sync("nobody"), _sync("org", exclude=("*",))])
def test_having_nothing_to_mirror_is_a_failure(
    tmp_path: Path,
    github: _Github,
    sync: GithubSyncConfig,
) -> None:
    """Success would hide a typo in an owner, or a token that lost its access."""
    with pytest.raises(ForgeListingError):
        _preview(_config(tmp_path, github, sync))


@pytest.mark.parametrize(
    ("token", "expected"),
    [
        (_TOKEN, ServiceAnswer()),
        (None, ServiceAnswer()),
        (
            "expired",
            ServiceAnswer(ServiceState.REFUSED, "Bad credentials (HTTP 401)"),
        ),
    ],
)
def test_preflight_tells_a_refusal_from_no_answer(
    tmp_path: Path,
    github: _Github,
    token: str | None,
    expected: ServiceAnswer,
) -> None:
    sync = _sync("org")
    assert (
        check_service(
            sync,
            _config(tmp_path, github, sync),
            {},
            credential_fn=(lambda _: SecretStr(token)) if token is not None else None,
        )
        == expected
    )


@pytest.mark.parametrize("status", [None, 503])
def test_being_offline_or_out_of_order_is_no_answer(
    tmp_path: Path,
    github: _Github,
    status: int | None,
) -> None:
    if status is None:
        github.url = "http://127.0.0.1:1"
    else:
        github.status = status
    sync = _sync("org")
    answer = check_service(
        sync,
        _config(tmp_path, github, sync),
        {},
        credential_fn=lambda _: SecretStr(_TOKEN),
    )
    assert answer.state is ServiceState.NO_ANSWER
