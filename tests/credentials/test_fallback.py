"""Tests for the variables that may hold a secret the provider does not have."""

import pytest

from nbkp.config import (
    Config,
    CredentialProvider,
    GithubService,
    LocalVolume,
    LuksEncryptionConfig,
    MountConfig,
)
from nbkp.credentials import CredentialError, build_credential_fn

_GITHUB = ("GH_TOKEN", "GITHUB_TOKEN")
_ENTERPRISE = ("GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN")


def _github(slug: str, url: str = "https://github.com") -> GithubService:
    return GithubService(slug=slug, type="github", url=url, credential_id="token")


def _retrieve(environ: dict[str, str]) -> str:
    retrieve, _ = build_credential_fn(
        CredentialProvider.ENV,
        None,
        prompt=lambda _: "",
        environ=environ,
        fallback_variables={"token": _GITHUB},
    )
    return retrieve("token")


@pytest.mark.parametrize(
    ("environ", "expected"),
    [
        ({"NBKP_PASSPHRASE_TOKEN": "own", "GH_TOKEN": "gh"}, "own"),
        ({"GH_TOKEN": "gh", "GITHUB_TOKEN": "github"}, "gh"),
        ({"GH_TOKEN": "", "GITHUB_TOKEN": "github"}, "github"),
    ],
)
def test_the_provider_comes_first(environ: dict[str, str], expected: str) -> None:
    assert _retrieve(environ) == expected


def test_a_secret_found_nowhere_names_the_variables() -> None:
    with pytest.raises(CredentialError) as raised:
        _retrieve({})
    assert raised.value.fallback_variables == _GITHUB


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://github.com", _GITHUB),
        ("https://acme.ghe.com", _GITHUB),
        ("https://git.example.com:8443", _ENTERPRISE),
        ("https://notghe.com", _ENTERPRISE),
    ],
)
def test_the_variables_depend_on_the_server(
    url: str,
    expected: tuple[str, ...],
) -> None:
    config = Config(services={"hub": _github("hub", url)})
    assert config.secret_variables() == {"token": expected}


def test_two_kinds_of_servers_sharing_a_token_have_no_variables() -> None:
    """Either variable would give its token to a server it is not for."""
    config = Config(
        services={
            "hub": _github("hub"),
            "work": _github("work", "https://git.example.com"),
        },
    )
    assert config.secret_variables() == {}


def test_a_passphrase_never_comes_from_the_variables() -> None:
    drive = LocalVolume(
        slug="drive",
        path="/mnt/drive",
        mount=MountConfig(
            device_uuid="5941f273-f73c-44c5-a3ef-fae7248db1b6",
            encryption=LuksEncryptionConfig(passphrase_id="token"),
        ),
    )
    config = Config(volumes={"drive": drive}, services={"hub": _github("hub")})
    assert config.secret_variables() == {}
