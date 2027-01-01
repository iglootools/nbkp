"""What nbkp asks of Forgejo's REST API."""

from collections.abc import Sequence
from typing import Any
from urllib.parse import quote

from pydantic import BaseModel, SecretStr, TypeAdapter

from nbkp.syncengine.forge.engine import ForgeApiError, ForgeRepository
from nbkp.syncengine.forge.rest import LISTING_RETRIES, RestApi, open_api
from nbkp.syncengine.service import ServiceState


class _Account(BaseModel):
    login: str


class _Version(BaseModel):
    version: str


class _Repository(BaseModel):
    full_name: str
    fork: bool
    has_wiki: bool
    external_wiki: dict[str, Any] | None = None
    """The address of a wiki that is not Forgejo's own."""


_ACCOUNT = TypeAdapter(_Account)
_REPOSITORIES = TypeAdapter(list[_Repository])
_VERSION = TypeAdapter(_Version)

# The most that a server gives by default. One that gives less has more pages.
_PAGE_SIZE = "50"


def check_access(url: str, token: SecretStr | None) -> None:
    """Ask who *token* belongs to, or without one, for the version of the server."""
    with open_api(_api_url(url), token, retries=0) as api:
        if token is not None:
            api.get("user", _ACCOUNT)
        else:
            api.get("version", _VERSION)


def list_repositories(
    url: str,
    token: SecretStr | None,
    owners: Sequence[str],
) -> list[ForgeRepository]:
    """Return the repositories of *owners*, users and organizations alike."""
    with open_api(_api_url(url), token, retries=LISTING_RETRIES) as api:
        accounts = (
            [_existing(api, owner) for owner in owners]
            if owners
            else [api.get("user", _ACCOUNT)]
        )
        found = {
            repository.full_name: ForgeRepository(
                full_name=repository.full_name,
                fork=repository.fork,
                may_have_wiki=repository.has_wiki and repository.external_wiki is None,
            )
            for account in accounts
            # Not `user/repos`, which adds those of others that the user works on.
            for repository in api.list_all(
                f"users/{quote(account.login, safe='')}/repos",
                _REPOSITORIES,
                limit=_PAGE_SIZE,
            )
        }
    return [found[name] for name in sorted(found)]


def _api_url(url: str) -> str:
    return f"{url}/api/v1"


def _existing(api: RestApi, owner: str) -> _Account:
    """Return the account of *owner*: a private one has an empty list otherwise."""
    account = api.find(f"users/{quote(owner, safe='')}", _ACCOUNT)
    if account is None:
        raise ForgeApiError(
            ServiceState.REFUSED,
            f"no user or organization '{owner}' that this account can see",
        )
    return account
