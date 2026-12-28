"""
What nbkp asks of GitHub's API. The only module that imports PyGithub.

PyGithub comes with an optional extra, so import this module only once
:func:`~nbkp.syncengine.github.engine.has_client` says it is there.
"""

from collections.abc import Generator, Iterator, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass

import requests
from github import Auth, Github, GithubException, GithubRetry, UnknownObjectException
from github.Repository import Repository
from pydantic import SecretStr

from nbkp.syncengine.service import ServiceState

_TIMEOUT_SECONDS = 15
# PyGithub retries 10 times by default, and waits as long as a rate limit asks, up to an
# hour. Being offline has to be found quickly, and a run cannot hang.
_RETRIES = 3
_MAX_RATE_LIMIT_WAIT_SECONDS = 90


class GithubApiError(Exception):
    """GitHub did not answer, or refused; *detail* says which, in its words."""

    def __init__(self, state: ServiceState, detail: str) -> None:
        """Build the error from what happened."""
        self.state = state
        self.detail = detail
        super().__init__(detail)


@dataclass(frozen=True)
class GithubRepository:
    """A repository as the listing gives it."""

    full_name: str
    """``<owner>/<name>``, spelled as GitHub does."""
    fork: bool


def check_access(url: str, token: SecretStr | None) -> None:
    """
    Ask GitHub who *token* belongs to, or without one, what its rate limits are.

    Raises :class:`GithubApiError` when it does not answer, or refuses *token*.
    """
    with _errors(), _client(url, token, retries=0) as client:
        if token is not None:
            client.get_user().login  # noqa: B018 -- reading it sends the request
        else:
            # GitHub Enterprise Server may have no rate limits: 404 is an answer too.
            with suppress(UnknownObjectException):
                client.current_rate_limits.update()


def list_repositories(
    url: str,
    token: SecretStr | None,
    owners: Sequence[str],
) -> list[GithubRepository]:
    """
    Return the repositories of *owners* that *token* can see, sorted by name.

    Without *owners*, those of the account *token* belongs to. Raises
    :class:`GithubApiError`.
    """
    with _errors(), _client(url, token, retries=_RETRIES) as client:
        found = {
            repository.full_name: GithubRepository(
                full_name=repository.full_name,
                fork=repository.fork,
            )
            for repository in _repositories(client, owners, signed_in=token is not None)
        }
    return [found[name] for name in sorted(found)]


def _repositories(
    client: Github,
    owners: Sequence[str],
    *,
    signed_in: bool,
) -> Iterator[Repository]:
    me = client.get_user() if signed_in else None
    if me is not None and not owners:
        yield from me.get_repos(affiliation="owner")
    for owner in owners:
        account = client.get_user(owner)
        if account.type == "Organization":
            yield from client.get_organization(owner).get_repos(type="all")
        elif me is not None and account.login == me.login:
            # The listing of a user has public repositories only, even one's own.
            yield from me.get_repos(affiliation="owner")
        else:
            yield from account.get_repos(type="owner")


@contextmanager
def _client(url: str, token: SecretStr | None, *, retries: int) -> Generator[Github]:
    client = Github(
        auth=Auth.Token(token.get_secret_value()) if token is not None else None,
        base_url=(
            "https://api.github.com" if url == "https://github.com" else f"{url}/api/v3"
        ),
        timeout=_TIMEOUT_SECONDS,
        retry=GithubRetry(
            total=retries,
            max_rate_limit_wait=_MAX_RATE_LIMIT_WAIT_SECONDS,
        ),
        user_agent="nbkp",
        per_page=100,
    )
    try:
        yield client
    finally:
        client.close()


_SERVER_ERROR = 500


@contextmanager
def _errors() -> Generator[None]:
    """Raise what goes wrong with a request as a :class:`GithubApiError`."""
    try:
        yield
    except requests.exceptions.SSLError as e:
        # Somebody answers, but not as GitHub.
        raise GithubApiError(ServiceState.REFUSED, str(e)) from e
    except requests.exceptions.RequestException as e:
        raise GithubApiError(ServiceState.NO_ANSWER, str(e)) from e
    except GithubException as e:
        # PyGithub sets its own message for some errors only.
        reason = e.data.get("message") if isinstance(e.data, dict) else None
        raise GithubApiError(
            ServiceState.NO_ANSWER
            if e.status >= _SERVER_ERROR
            else ServiceState.REFUSED,
            f"{reason or 'no reason given'} (HTTP {e.status})",
        ) from e
