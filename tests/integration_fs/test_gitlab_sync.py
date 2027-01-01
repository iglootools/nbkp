"""Integration tests: forge syncs from a server that speaks GitLab's API and git."""

from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from typing import Literal
from urllib.parse import parse_qsl, urlsplit

import pytest
from pydantic import SecretStr

from nbkp.config import (
    Config,
    ForgeSyncConfig,
    GitlabService,
    LocalVolume,
    SyncEndpoint,
)
from nbkp.syncengine.forge.gitlab.api import list_repositories
from nbkp.syncengine.forge.mirroring import (
    ForgeListingError,
    check_service,
    mirror_accounts,
)
from nbkp.syncengine.service import ServiceAnswer, ServiceState
from tests.forge_server import (
    ApiAnswer,
    SignInToGit,
    create_repositories,
    serve_forge,
)

_TOKEN = "s3cret"

type _Body = Mapping[str, object] | Sequence[Mapping[str, object]]


def _project(
    name: str,
    *,
    fork: bool = False,
    code: str = "enabled",
    wiki: str = "enabled",
) -> dict[str, object]:
    return {
        "path_with_namespace": name,
        "repository_access_level": code,
        "wiki_access_level": wiki,
        # Left out, not null, of a project that is not a fork.
        **({"forked_from_project": {"id": 1}} if fork else {}),
    }


class _Gitlab:
    """A GitLab where ``me`` signs in, with a group, its subgroup and another user."""

    def __init__(self) -> None:
        self.url = ""
        self.status = 200
        self.page_size = 100
        self.asked: list[tuple[str, Mapping[str, str]]] = []

    def _body(self, path: str, query: Mapping[str, str], *, signed_in: bool) -> _Body:
        users = {"me": 1, "someone": 2}
        group = [
            _project("group/public"),
            _project("group/sub/tool"),
            _project("group/other/tool"),
            _project("group/wiki-only", code="disabled"),
            *([_project("group/private")] if signed_in else []),
        ]
        return {
            **({"/user": {"id": 1}} if signed_in else {}),
            "/projects": [{"path_with_namespace": "any/project"}],
            "/users": [
                {"id": id_}
                for name, id_ in users.items()
                if name == query.get("username", "").lower()
            ],
            "/users/1/projects": [
                _project("me/mine"),
                _project("me/fork", fork=True, wiki="disabled"),
            ],
            # What someone not signed in gets of a user.
            "/users/2/projects": [
                _project("someone/theirs")
                if signed_in
                else {"path_with_namespace": "someone/theirs"},
            ],
            "/groups/group": {"id": 10},
            "/groups/group%2Fsub": {"id": 11},
            "/groups/group/projects": group,
            "/groups/group%2Fsub/projects": [_project("group/sub/tool")],
        }[path]

    def answer_request(self, path: str, authorization: str) -> ApiAnswer:
        """Answer as the server does in its present state."""
        url = urlsplit(path)
        query = dict(parse_qsl(url.query))
        self.asked.append((url.path, query))
        if self.status != 200:
            return ApiAnswer({"message": "Out of order"}, self.status)
        signed_in = authorization == f"Bearer {_TOKEN}"
        if authorization and not signed_in:
            # As Forgejo does.
            refused = authorization.removeprefix("Bearer ")
            return ApiAnswer({"message": f"no such token: {refused}"}, 401)
        try:
            body = self._body(url.path, query, signed_in=signed_in)
        except KeyError:
            return ApiAnswer({"message": "404 Not Found"}, 404)
        if isinstance(body, Mapping) or "page" not in query:
            return ApiAnswer(body)
        end = int(query["page"]) * self.page_size
        link = '<http://elsewhere.invalid/>; rel="next"' if end < len(body) else ""
        return ApiAnswer(
            body[end - self.page_size : end],
            headers={"Link": link} if link else {},
        )


@pytest.fixture
def gitlab(tmp_path: Path) -> Iterator[_Gitlab]:
    served = tmp_path / "served"
    served.mkdir()
    fake = _Gitlab()
    with serve_forge(
        served,
        api_path="/api/v4",
        answer=fake.answer_request,
        sign_in=SignInToGit("oauth2", _TOKEN),
    ) as url:
        fake.url = url
        yield fake


def _sync(
    *owners: str,
    exclude: tuple[str, ...] = (),
    forks: bool = True,
    layout: Literal["nested", "flat"] = "nested",
) -> ForgeSyncConfig:
    return ForgeSyncConfig(
        slug="s",
        service="lab",
        destination="mirrors",
        owners=list(owners),
        exclude=list(exclude),
        forks=forks,
        layout=layout,
        protocol="https",
    )


def _config(
    tmp_path: Path,
    gitlab: _Gitlab,
    sync: ForgeSyncConfig,
    *,
    token: bool = True,
) -> Config:
    """Return *sync* over the fake server, whose plain http a real config refuses."""
    (tmp_path / "v").mkdir(exist_ok=True)
    service = GitlabService(
        slug="lab",
        type="gitlab",
        credential_id="t" if token else None,
    )
    return Config(
        volumes={"v": LocalVolume(slug="v", path=str(tmp_path / "v"))},
        services={"lab": service},
        sync_endpoints={"mirrors": SyncEndpoint(slug="mirrors", volume="v")},
        syncs={"s": sync},
    ).model_copy(
        update={"services": {"lab": service.model_copy(update={"url": gitlab.url})}},
    )


def _mirror(
    tmp_path: Path,
    gitlab: _Gitlab,
    sync: ForgeSyncConfig,
    *,
    token: bool = True,
    dry_run: bool = True,
) -> str:
    result = mirror_accounts(
        sync,
        _config(tmp_path, gitlab, sync, token=token),
        dry_run=dry_run,
        resolved_endpoints={},
        credential_fn=lambda _: SecretStr(_TOKEN),
    )
    assert result.returncode == 0, result.stdout
    return result.stdout


def _listed(output: str, url: str) -> list[str]:
    prefix = f"would clone {url}/"
    return [
        line.removeprefix(prefix).split()[0].removesuffix(".git")
        for line in output.splitlines()
        if line.startswith(prefix)
    ]


@pytest.mark.parametrize(
    ("sync", "token", "expected"),
    [
        (_sync(), True, ["me/fork", "me/mine"]),
        (_sync(forks=False), True, ["me/mine"]),
        (_sync("Me"), True, ["me/fork", "me/mine"]),
        (_sync("someone"), False, ["someone/theirs"]),
        (
            _sync("group"),
            True,
            ["group/other/tool", "group/private", "group/public", "group/sub/tool"],
        ),
        (_sync("group"), False, ["group/other/tool", "group/public", "group/sub/tool"]),
        (_sync("group/sub", "someone"), True, ["group/sub/tool", "someone/theirs"]),
        (_sync("group", exclude=("tool", "*/priv*")), True, ["group/public"]),
    ],
)
def test_it_mirrors_what_the_token_can_see(
    tmp_path: Path,
    gitlab: _Gitlab,
    sync: ForgeSyncConfig,
    expected: list[str],
    *,
    token: bool,
) -> None:
    output = _mirror(tmp_path, gitlab, sync, token=token)
    assert _listed(output, gitlab.url) == expected


def test_a_group_is_listed_with_its_subgroups_and_nothing_shared(
    tmp_path: Path,
    gitlab: _Gitlab,
) -> None:
    _mirror(tmp_path, gitlab, _sync("group"))
    [query] = [q for path, q in gitlab.asked if path == "/groups/group/projects"]
    assert query["include_subgroups"] == "true"
    assert query["with_shared"] == "false"


def test_every_page_is_read_from_the_same_server(
    tmp_path: Path,
    gitlab: _Gitlab,
) -> None:
    """The link to the next page may have an address that only the server uses."""
    gitlab.page_size = 2
    output = _mirror(tmp_path, gitlab, _sync("group"))
    assert len(_listed(output, gitlab.url)) == 4


def test_forks_are_not_guessed_at(tmp_path: Path, gitlab: _Gitlab) -> None:
    with pytest.raises(ForgeListingError, match="which repositories are forks"):
        _mirror(tmp_path, gitlab, _sync("someone", forks=False), token=False)


def test_an_owner_that_does_not_exist_is_a_failure(
    tmp_path: Path,
    gitlab: _Gitlab,
) -> None:
    with pytest.raises(ForgeListingError, match="nobody"):
        _mirror(tmp_path, gitlab, _sync("nobody"))


@pytest.mark.parametrize(
    ("layout", "expected"),
    [
        (
            "nested",
            ["127.0.0.1/group/other/tool.git", "127.0.0.1/group/sub/tool.git"],
        ),
        # The subgroup stays: a name may be used once in each.
        ("flat", ["other/tool.git", "sub/tool.git"]),
    ],
)
def test_private_projects_are_mirrored_with_the_token(
    tmp_path: Path,
    gitlab: _Gitlab,
    layout: Literal["nested", "flat"],
    expected: list[str],
) -> None:
    create_repositories(tmp_path / "served", "group/sub/tool", "group/other/tool")
    sync = _sync("group", exclude=("p*",), layout=layout)

    output = _mirror(tmp_path, gitlab, sync, dry_run=False)

    assert _TOKEN not in output
    mirrors = tmp_path / "v"
    assert sorted(str(p.relative_to(mirrors)) for p in mirrors.glob("**/*.git")) == (
        expected
    )


@pytest.mark.parametrize(
    ("token", "expected"),
    [
        (_TOKEN, ServiceAnswer()),
        (None, ServiceAnswer()),
        # The server repeated the token.
        (
            "expired",
            ServiceAnswer(ServiceState.REFUSED, "no such token: *** (HTTP 401)"),
        ),
    ],
)
def test_preflight_tells_a_refusal_from_no_answer(
    tmp_path: Path,
    gitlab: _Gitlab,
    token: str | None,
    expected: ServiceAnswer,
) -> None:
    sync = _sync("group")
    answer = check_service(
        sync,
        _config(tmp_path, gitlab, sync),
        {},
        credential_fn=(lambda _: SecretStr(token)) if token is not None else None,
    )
    assert answer == expected


@pytest.mark.parametrize("status", [None, 503])
def test_being_offline_or_out_of_order_is_no_answer(
    tmp_path: Path,
    gitlab: _Gitlab,
    status: int | None,
) -> None:
    if status is None:
        gitlab.url = "http://127.0.0.1:1"
    else:
        gitlab.status = status
    sync = _sync("group")
    answer = check_service(
        sync,
        _config(tmp_path, gitlab, sync),
        {},
        credential_fn=lambda _: SecretStr(_TOKEN),
    )
    assert answer.state is ServiceState.NO_ANSWER


def test_a_wiki_that_is_turned_off_is_not_looked_for(gitlab: _Gitlab) -> None:
    def may_have_wiki(owner: str, token: SecretStr | None) -> dict[str, bool]:
        found = list_repositories(gitlab.url, token, [owner])
        return {each.full_name: each.may_have_wiki for each in found}

    assert may_have_wiki("me", SecretStr(_TOKEN)) == {"me/mine": True, "me/fork": False}
    # The short answer does not tell.
    assert may_have_wiki("someone", None) == {"someone/theirs": True}
