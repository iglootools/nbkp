"""Integration tests: forge syncs from a real Forgejo server."""

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

import pytest
import requests
from pydantic import SecretStr, TypeAdapter

from nbkp.config import (
    Config,
    ForgejoService,
    ForgeSyncConfig,
    LocalVolume,
    SshEndpoint,
    SyncEndpoint,
)
from nbkp.demo.graph import FORGEJO_USER
from nbkp.demo.hosts import start_forgejo
from nbkp.remote.testkit.constants import FORGEJO_PASSWORD
from nbkp.remote.testkit.docker import forgejo_url
from nbkp.syncengine.forge.forgejo.api import list_repositories
from nbkp.syncengine.forge.mirroring import (
    ForgeListingError,
    check_service,
    mirror_accounts,
)
from nbkp.syncengine.service import ServiceAnswer, ServiceState
from tests._runtime import Capability

pytestmark = pytest.mark.needs(Capability.REMOTE_FORGEJO)

_OBJECT = TypeAdapter(dict[str, object])


@dataclass(frozen=True)
class _Forgejo:
    """The server, whose accounts all have the same password."""

    url: str

    def post(
        self,
        path: str,
        body: Mapping[str, str | bool | list[str]],
        *,
        user: str = "me",
    ) -> Mapping[str, object]:
        """Create something through the API, as *user*."""
        response = requests.post(
            f"{self.url}/api/v1/{path}",
            json={**body},
            auth=(user, FORGEJO_PASSWORD),
            timeout=30,
        )
        response.raise_for_status()
        return _OBJECT.validate_json(response.content)

    def create_user(self, name: str) -> None:
        body: dict[str, str | bool | list[str]] = {
            "username": name,
            "email": f"{name}@example.com",
            "password": FORGEJO_PASSWORD,
            "must_change_password": False,
        }
        self.post("admin/users", body, user=FORGEJO_USER)

    def create_repository(
        self,
        owner_path: str,
        name: str,
        *,
        private: bool = False,
        user: str = "me",
    ) -> None:
        body: dict[str, str | bool | list[str]] = {
            "name": name,
            "private": private,
            "auto_init": True,
        }
        self.post(f"{owner_path}/repos", body, user=user)


@pytest.fixture(scope="module")
def forgejo(storage_endpoint: SshEndpoint) -> _Forgejo:
    """Start a server where `me` has an organization, and works with `someone`."""
    start_forgejo(storage_endpoint)
    server = _Forgejo(forgejo_url(storage_endpoint))
    for name in ("me", "someone"):
        server.create_user(name)
    server.post("orgs", {"username": "team", "visibility": "private"})
    server.create_repository("user", "mine")
    server.create_repository("user", "secret", private=True)
    # Base64 of "hi". The others have a wiki without a page.
    page: dict[str, str | bool | list[str]] = {
        "title": "Home",
        "content_base64": "aGk=",
    }
    server.post("repos/me/secret/wiki/new", page)
    server.create_repository("orgs/team", "plans", private=True)
    server.create_repository("user", "theirs", user="someone")
    server.create_repository("user", "shared", private=True, user="someone")
    server.post("repos/someone/theirs/forks", {"name": "fork"})
    return server


@pytest.fixture(scope="module")
def token(forgejo: _Forgejo) -> SecretStr:
    """Return a token with the scopes that the documentation names."""
    created = forgejo.post(
        "users/me/tokens",
        {"name": "nbkp", "scopes": ["read:user", "read:repository"]},
    )
    return SecretStr(str(created["sha1"]))


def _config(
    tmp_path: Path,
    forgejo: _Forgejo,
    *owners: str,
    signed_in: bool = True,
) -> tuple[ForgeSyncConfig, Config]:
    sync = ForgeSyncConfig(
        slug="s",
        service="forge",
        destination="mirrors",
        owners=list(owners),
        protocol="https",
    )
    (tmp_path / "v").mkdir()
    config = Config(
        volumes={"v": LocalVolume(slug="v", path=str(tmp_path / "v"))},
        services={
            "forge": ForgejoService(
                slug="forge",
                type="forgejo",
                url=forgejo.url,
                credential_id="t" if signed_in else None,
            ),
        },
        sync_endpoints={"mirrors": SyncEndpoint(slug="mirrors", volume="v")},
        syncs={"s": sync},
    )
    return sync, config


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
    forgejo: _Forgejo,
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
    forgejo: _Forgejo,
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
        "me/secret.wiki.git",
        "team/plans.git",
    ]


def test_public_repositories_need_no_token(tmp_path: Path, forgejo: _Forgejo) -> None:
    sync, config = _config(tmp_path, forgejo, "someone", signed_in=False)

    assert check_service(sync, config, {}, credential_fn=None) == ServiceAnswer()
    result = mirror_accounts(sync, config, resolved_endpoints={})

    assert result.returncode == 0, result.stdout
    assert _mirrors(tmp_path) == ["someone/theirs.git"]


def test_a_token_that_is_refused_is_not_shown(
    tmp_path: Path,
    forgejo: _Forgejo,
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
    forgejo: _Forgejo,
) -> None:
    sync, config = _config(tmp_path, forgejo, "nobody", signed_in=False)
    with pytest.raises(ForgeListingError, match="nobody"):
        mirror_accounts(sync, config, resolved_endpoints={})
