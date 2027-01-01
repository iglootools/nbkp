"""Integration tests: forge syncs from a real Forgejo server."""

import subprocess
from collections.abc import Callable, Generator
from pathlib import Path
from typing import Literal

import pytest
from pydantic import SecretStr

from nbkp.config import (
    Config,
    ForgejoService,
    ForgeSyncConfig,
    LocalVolume,
    SyncEndpoint,
)
from nbkp.syncengine.forge.forgejo.api import list_repositories
from nbkp.syncengine.forge.mirroring import (
    ForgeListingError,
    check_service,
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
from tests._runtime import Capability
from tests._runtime.shared.forgejo import Forgejo, open_forgejo

pytestmark = pytest.mark.needs(Capability.FORGEJO)


def _add_repository(
    forgejo: Forgejo,
    owner_path: str,
    name: str,
    *,
    private: bool = False,
    user: str | None = None,
) -> None:
    forgejo.post(
        f"{owner_path}/repos",
        {"name": name, "private": private, "auto_init": True},
        user=user,
    )


@pytest.fixture(scope="module")
def forgejo(
    tmp_path_factory: pytest.TempPathFactory,
    worker_id: str,
) -> Generator[Forgejo]:
    """Start a server where `me` has an organization, and works with `someone`."""
    base = tmp_path_factory.getbasetemp()
    shared_dir = base if worker_id == "master" else base.parent
    with open_forgejo(shared_dir, worker_id) as server:
        server.create_user("someone")
        server.post("orgs", {"username": "team", "visibility": "private"})
        for name, private in (("mine", False), ("secret", True)):
            _add_repository(server, "user", name, private=private)
        _add_repository(server, "orgs/team", "plans", private=True)
        for name, private in (("theirs", False), ("shared", True)):
            _add_repository(server, "user", name, private=private, user="someone")
        server.post("repos/someone/theirs/forks", {"name": "fork"})
        yield server


@pytest.fixture(scope="module")
def token(forgejo: Forgejo) -> SecretStr:
    """Return a token with the scopes that the documentation names."""
    created = forgejo.post(
        f"users/{forgejo.user}/tokens",
        {"name": "nbkp", "scopes": ["read:user", "read:repository"]},
    )
    return SecretStr(str(created["sha1"]))


def _config(
    tmp_path: Path,
    forgejo: Forgejo,
    *owners: str,
    protocol: Literal["ssh", "https"] = "https",
    signed_in: bool = True,
) -> tuple[ForgeSyncConfig, Config]:
    """Return a sync over the server, whose plain http a real config refuses."""
    service = ForgejoService(
        slug="forge",
        type="forgejo",
        url="https://forge.example.com",
        ssh_url=f"ssh://git@127.0.0.1:{forgejo.ssh_port}",
        credential_id="t" if signed_in else None,
    )
    sync = ForgeSyncConfig(
        slug="s",
        service="forge",
        destination="mirrors",
        owners=list(owners),
        protocol=protocol,
    )
    (tmp_path / "v").mkdir()
    config = Config(
        volumes={"v": LocalVolume(slug="v", path=str(tmp_path / "v"))},
        services={"forge": service},
        sync_endpoints={"mirrors": SyncEndpoint(slug="mirrors", volume="v")},
        syncs={"s": sync},
    )
    reached = service.model_copy(update={"url": forgejo.url})
    return sync, config.model_copy(update={"services": {"forge": reached}})


def _mirrors(tmp_path: Path) -> list[str]:
    root = tmp_path / "v" / "127.0.0.1"
    return sorted(str(path.relative_to(root)) for path in root.glob("*/*.git"))


@pytest.mark.parametrize(
    ("owners", "signed_in", "expected"),
    [
        # Not the repository of someone else that `me` may read.
        ([], True, ["me/fork", "me/mine", "me/secret"]),
        (["me"], False, ["me/fork", "me/mine"]),
        (["Team", "someone"], True, ["someone/theirs", "team/plans"]),
    ],
)
def test_it_lists_what_the_token_can_see(
    forgejo: Forgejo,
    token: SecretStr,
    owners: list[str],
    expected: list[str],
    *,
    signed_in: bool,
) -> None:
    found = list_repositories(forgejo.url, token if signed_in else None, owners)
    assert [repository.full_name for repository in found] == expected
    assert [r.full_name for r in found if r.fork is True] == (
        ["me/fork"] if "me/fork" in expected else []
    )


def test_private_repositories_are_mirrored_with_the_token(
    tmp_path: Path,
    forgejo: Forgejo,
    token: SecretStr,
) -> None:
    sync, config = _config(tmp_path, forgejo, "me", "team")

    assert check_service(sync, config, {}, credential_fn=lambda _: token) == (
        ServiceAnswer()
    )
    result = mirror_accounts(
        sync,
        config,
        resolved_endpoints={},
        credential_fn=lambda _: token,
    )

    assert result.returncode == 0, result.stdout
    assert token.get_secret_value() not in result.stdout
    assert _mirrors(tmp_path) == [
        "me/fork.git",
        "me/mine.git",
        "me/secret.git",
        "team/plans.git",
    ]


def test_public_repositories_need_no_token(tmp_path: Path, forgejo: Forgejo) -> None:
    sync, config = _config(tmp_path, forgejo, "someone", signed_in=False)

    assert check_service(sync, config, {}, credential_fn=None) == ServiceAnswer()
    result = mirror_accounts(sync, config, resolved_endpoints={})

    assert result.returncode == 0, result.stdout
    assert _mirrors(tmp_path) == ["someone/theirs.git"]


def test_git_signs_in_over_ssh_on_another_port(
    tmp_path: Path,
    forgejo: Forgejo,
    token: SecretStr,
) -> None:
    key = tmp_path / "key"
    subprocess.run(
        ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)],
        check=True,
    )
    sync, config = _config(tmp_path, forgejo, "me", protocol="ssh")
    ssh = (
        f"ssh -F /dev/null -i {key} -o IdentitiesOnly=yes -o IdentityAgent=none"
        " -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null"
    )

    def with_key(cmd: list[str]) -> list[str]:
        return ["env", f"GIT_SSH_COMMAND={ssh}", *cmd]

    def run(
        cmd: list[str],
        *_args: object,
        **_kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            with_key(cmd),
            check=False,
            capture_output=True,
            text=True,
        )

    def run_process(
        cmd: list[str],
        on_output: Callable[[str], None] | None,
        *,
        stop: StopMethod,
        secrets: Secrets = NO_SECRETS,
        files: SentFiles = NO_FILES,
    ) -> subprocess.CompletedProcess[str]:
        return run_local_process(
            with_key(cmd),
            on_output,
            stop=stop,
            secrets=secrets,
            files=files,
        )

    def check() -> ServiceAnswer:
        return check_service(sync, config, {}, credential_fn=lambda _: token, run=run)

    assert check().state is ServiceState.REFUSED
    public_key = key.with_suffix(".pub").read_text()
    forgejo.post("user/keys", {"title": "nbkp", "key": public_key})
    assert check() == ServiceAnswer()

    result = mirror_accounts(
        sync,
        config,
        resolved_endpoints={},
        credential_fn=lambda _: token,
        run_process=run_process,
    )

    assert result.returncode == 0, result.stdout
    assert _mirrors(tmp_path) == ["me/fork.git", "me/mine.git", "me/secret.git"]


def test_a_token_that_is_refused_is_not_shown(
    tmp_path: Path,
    forgejo: Forgejo,
) -> None:
    """Forgejo repeats it in its message."""
    wrong = "0123456789" * 4
    sync, config = _config(tmp_path, forgejo)
    answer = check_service(
        sync,
        config,
        {},
        credential_fn=lambda _: SecretStr(wrong),
    )
    assert answer.state is ServiceState.REFUSED
    assert wrong not in answer.detail
    assert "***" in answer.detail


def test_an_owner_that_does_not_exist_is_a_failure(
    tmp_path: Path,
    forgejo: Forgejo,
) -> None:
    sync, config = _config(tmp_path, forgejo, "nobody", signed_in=False)
    with pytest.raises(ForgeListingError, match="nobody"):
        mirror_accounts(sync, config, resolved_endpoints={})
