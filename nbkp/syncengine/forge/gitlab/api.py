"""What nbkp asks of GitLab's REST API."""

from collections.abc import Iterator, Sequence
from typing import Any
from urllib.parse import quote

from pydantic import BaseModel, SecretStr, TypeAdapter

from nbkp.syncengine.forge.engine import ForgeApiError, ForgeRepository
from nbkp.syncengine.forge.rest import LISTING_RETRIES, RestApi, open_api
from nbkp.syncengine.service import ServiceState


class _Account(BaseModel):
    id: int


class _Project(BaseModel):
    path_with_namespace: str
    forked_from_project: dict[str, Any] | None = None
    repository_access_level: str | None = None
    """Left out of the short answer that someone not signed in may get."""
    wiki_access_level: str | None = None
    """Left out of it too."""

    @property
    def is_fork(self) -> bool | None:
        """Return whether it is a fork, ``None`` when the short answer does not say."""
        return (
            None
            if self.repository_access_level is None
            else self.forked_from_project is not None
        )


_ACCOUNT = TypeAdapter(_Account)
_ACCOUNTS = TypeAdapter(list[_Account])
_PROJECTS = TypeAdapter(list[_Project])


def check_access(url: str, token: SecretStr | None) -> None:
    """Ask who *token* belongs to, or without one, for any public project."""
    with open_api(_api_url(url), token, retries=0) as api:
        if token is not None:
            api.get("user", _ACCOUNT)
        else:
            api.get("projects", _PROJECTS, per_page="1")


def list_repositories(
    url: str,
    token: SecretStr | None,
    owners: Sequence[str],
) -> list[ForgeRepository]:
    """Return the repositories of *owners*, those of their subgroups included."""
    with open_api(_api_url(url), token, retries=LISTING_RETRIES) as api:
        found = {
            project.path_with_namespace: ForgeRepository(
                full_name=project.path_with_namespace,
                fork=project.is_fork,
                may_have_wiki=project.wiki_access_level != "disabled",
            )
            for project in _projects(api, owners)
            # One without a repository has nothing to clone, and git would fail on it.
            if project.repository_access_level != "disabled"
        }
    return [found[name] for name in sorted(found)]


def _api_url(url: str) -> str:
    return f"{url}/api/v4"


def _projects(api: RestApi, owners: Sequence[str]) -> Iterator[_Project]:
    if not owners:
        yield from _projects_of_user(api, api.get("user", _ACCOUNT))
    for owner in owners:
        group = f"groups/{quote(owner, safe='')}"
        if api.find(group, _ACCOUNT, with_projects="false") is not None:
            yield from api.list_all(
                f"{group}/projects",
                _PROJECTS,
                include_subgroups="true",
                # Those of other groups are not this owner's.
                with_shared="false",
                **_WHOLE_PAGES,
            )
        else:
            users = api.get("users", _ACCOUNTS, username=owner)
            if not users:
                raise ForgeApiError(
                    ServiceState.REFUSED,
                    f"no group or user '{owner}' that this account can see",
                )
            yield from _projects_of_user(api, users[0])


def _projects_of_user(api: RestApi, user: _Account) -> Iterator[_Project]:
    return api.list_all(f"users/{user.id}/projects", _PROJECTS, **_WHOLE_PAGES)


# In the order they were created, so that a new one does not shift the next page.
_WHOLE_PAGES = {"per_page": "100", "order_by": "id", "sort": "asc"}
