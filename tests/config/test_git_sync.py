"""Tests for git syncs in the config: which are accepted, and why not."""

from typing import Any

import pydantic
import pytest

from nbkp.config import Config, ConfigValidationErrorKind, GitSyncConfig, SyncSlug
from nbkp.config.output import format_validation_problem

_NBKP = "https://github.com/iglootools/nbkp.git"
_NOTES = "git@example.com:notes"


def _raw(sync: dict[str, Any], volume: str = "here") -> dict[str, Any]:
    return {
        "ssh-endpoints": {"nas": {"host": "nas.local"}},
        "volumes": {
            "here": {"type": "local", "path": "/here"},
            "there": {"type": "remote", "ssh-endpoint": "nas", "path": "/there"},
        },
        "sync-endpoints": {
            "projects": {"volume": "here", "subdir": "projects"},
            "mirrors": {"volume": volume, "subdir": "mirrors"},
        },
        "syncs": {"s": {"type": "git", "destination": "mirrors", **sync}},
    }


def _problem(raw: dict[str, Any]) -> tuple[ConfigValidationErrorKind, str]:
    """Return the kind and the message of the validation error of *raw*."""
    with pytest.raises(pydantic.ValidationError) as caught:
        Config.model_validate(raw)
    [error] = caught.value.errors()
    kind = ConfigValidationErrorKind(error["type"])
    return kind, format_validation_problem(kind, error.get("ctx", {}))


@pytest.mark.parametrize(
    ("url", "mirror_path", "origin"),
    [
        (_NBKP, "github.com/iglootools/nbkp.git", "https://github.com"),
        (
            "https://Example.com:8443/a/",
            "example.com/a.git",
            "https://example.com:8443",
        ),
        (
            "ssh://git@example.com:22/~me/a",
            "example.com/~me/a.git",
            "ssh://example.com:22",
        ),
        ("git@example.com:me/a.git", "example.com/me/a.git", "ssh://example.com"),
        ("nas:/srv/a", "nas/srv/a.git", "ssh://nas"),
    ],
)
def test_a_mirror_is_filed_under_its_server_and_path(
    url: str,
    mirror_path: str,
    origin: str,
) -> None:
    sync = GitSyncConfig(slug="s", destination="mirrors", repositories=[url])
    [parsed] = sync.urls
    assert (parsed.mirror_path, parsed.origin) == (mirror_path, origin)


@pytest.mark.parametrize(
    "url",
    [
        "",
        "https://",
        "https://example.com",
        "https://example.com/",
        # Out of the destination, or over a repository's own files.
        "https://example.com/../../a",
        "https://../a",
        "https://example.com/a/.git",
        # Would run a program, or be read as an option.
        "ext::sh -c id",
        "--upload-pack=id",
        "-oProxyCommand=id:a",
        "https://example.com/a\nb",
    ],
)
def test_a_url_git_should_not_get_is_refused(url: str) -> None:
    kind, _ = _problem(_raw({"repositories": [url]}))
    assert kind == ConfigValidationErrorKind.INVALID_GIT_URL


@pytest.mark.parametrize(
    "url",
    ["/srv/git/a.git", "file:///srv/a", "notes", "./notes", "../a:b", "~/notes"],
)
def test_a_repository_on_the_host_itself_is_refused(url: str) -> None:
    kind, message = _problem(_raw({"repositories": [_NBKP, url]}))
    assert kind == ConfigValidationErrorKind.GIT_LOCAL_PATH
    assert url in message
    assert "'source'" in message


def test_a_password_in_a_url_is_refused_and_not_repeated() -> None:
    kind, message = _problem(_raw({"repositories": ["https://me:s3cret@host.com/a"]}))
    assert kind == ConfigValidationErrorKind.GIT_URL_WITH_PASSWORD
    assert "s3cret" not in message


@pytest.mark.parametrize("what", [{}, {"source": "projects", "repositories": [_NBKP]}])
def test_it_mirrors_either_a_list_or_a_source(what: dict[str, Any]) -> None:
    kind, _ = _problem(_raw(what))
    assert kind == ConfigValidationErrorKind.GIT_WHAT_TO_MIRROR


def test_only_what_is_below_a_source_can_be_excluded() -> None:
    kind, _ = _problem(_raw({"repositories": [_NBKP], "exclude": ["nbkp"]}))
    assert kind == ConfigValidationErrorKind.GIT_EXCLUDE_WITHOUT_SOURCE


def test_two_repositories_cannot_share_a_mirror() -> None:
    kind, message = _problem(
        _raw({"repositories": [_NBKP, "git@github.com:Iglootools/nbkp"]}),
    )
    assert kind == ConfigValidationErrorKind.GIT_SHARED_MIRROR
    assert "github.com/iglootools/nbkp.git" in message


@pytest.mark.parametrize(
    "what",
    [
        {"source": "projects"},
        {"repositories": [_NOTES]},
        {"repositories": ["http://example.com/a"]},
        {"repositories": [_NBKP, "https://example.com/a"]},
        {"repositories": [_NBKP, "https://github.com:8443/a"]},
    ],
)
def test_a_credential_is_for_one_https_server(what: dict[str, Any]) -> None:
    kind, _ = _problem(_raw({**what, "credential-id": "token"}))
    assert kind == ConfigValidationErrorKind.GIT_CREDENTIAL_SERVER


def test_a_credential_reaches_a_remote_host_only_when_allowed() -> None:
    sync = {"repositories": [_NBKP], "credential-id": "token"}
    kind, _ = _problem(_raw(sync, volume="there"))
    assert kind == ConfigValidationErrorKind.CREDENTIALS_ON_REMOTE

    config = Config.model_validate(_raw({**sync, "allow-remote": True}, volume="there"))
    assert config.syncs[SyncSlug("s")].credential_ids == ("token",)


def test_a_source_must_be_on_the_host_of_the_mirrors() -> None:
    kind, _ = _problem(_raw({"source": "projects"}, volume="there"))
    assert kind == ConfigValidationErrorKind.SYNC_ACROSS_HOSTS
