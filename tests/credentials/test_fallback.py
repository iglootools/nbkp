"""Tests for the variables that may hold a secret the provider does not have."""

import subprocess

import pytest
from pydantic import SecretStr

from nbkp.config import (
    Config,
    CredentialId,
    CredentialProvider,
    GithubService,
    LocalVolume,
    LuksEncryptionConfig,
    SecretFallback,
    UdisksMountConfig,
)
from nbkp.credentials import (
    CommandFn,
    CredentialError,
    CredentialErrorKind,
    build_credential_fn,
)

_GITHUB = ("GH_TOKEN", "GITHUB_TOKEN")
_ENTERPRISE = ("GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN")
_FALLBACK = SecretFallback(
    variables=_GITHUB,
    command=("gh", "auth", "token", "--hostname", "github.com"),
    sign_in=("gh", "auth", "login", "--hostname", "github.com"),
)


def _signed_out(command: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(command, 1, "", "no oauth token found")


def _signed_in(command: list[str]) -> subprocess.CompletedProcess[str]:
    assert command == list(_FALLBACK.command)
    return subprocess.CompletedProcess(command, 0, "login\n", "")


def _prints_nothing(command: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(command, 0, "\n", "")


def _not_installed(command: list[str]) -> subprocess.CompletedProcess[str]:
    raise FileNotFoundError(command[0])


def _github(slug: str, url: str = "https://github.com") -> GithubService:
    return GithubService(slug=slug, type="github", url=url, credential_id="token")


def _retrieve(environ: dict[str, str], run: CommandFn = _signed_in) -> SecretStr:
    retrieve, _ = build_credential_fn(
        CredentialProvider.ENV,
        None,
        prompt=lambda _: SecretStr(""),
        environ=environ,
        run=run,
        fallbacks={CredentialId("token"): _FALLBACK},
    )
    return retrieve(CredentialId("token"))


@pytest.mark.parametrize(
    ("environ", "expected"),
    [
        ({"NBKP_PASSPHRASE_TOKEN": "own", "GH_TOKEN": "gh"}, "own"),
        ({"GH_TOKEN": "gh", "GITHUB_TOKEN": "github"}, "gh"),
        ({"GH_TOKEN": "", "GITHUB_TOKEN": "github"}, "github"),
        ({"GH_TOKEN": ""}, "login"),
    ],
)
def test_the_provider_comes_first_and_the_account_of_gh_last(
    environ: dict[str, str],
    expected: str,
) -> None:
    assert _retrieve(environ) == SecretStr(expected)


@pytest.mark.parametrize("run", [_signed_out, _prints_nothing, _not_installed])
def test_a_secret_found_nowhere_says_where_it_could_be(run: CommandFn) -> None:
    with pytest.raises(CredentialError) as raised:
        _retrieve({}, run)
    assert raised.value.kind is CredentialErrorKind.ENV_UNSET
    assert raised.value.fallback == _FALLBACK


@pytest.mark.parametrize(
    ("url", "variables", "host"),
    [
        ("https://github.com", _GITHUB, "github.com"),
        ("https://acme.ghe.com", _GITHUB, "acme.ghe.com"),
        ("https://git.example.com:8443", _ENTERPRISE, "git.example.com"),
        ("https://notghe.com", _ENTERPRISE, "notghe.com"),
    ],
)
def test_the_fallback_depends_on_the_server(
    url: str,
    variables: tuple[str, ...],
    host: str,
) -> None:
    config = Config(services={"hub": _github("hub", url)})
    fallback = config.secret_fallbacks()[CredentialId("token")]
    assert fallback.variables == variables
    assert fallback.command == ("gh", "auth", "token", "--hostname", host)


def test_two_servers_sharing_a_token_have_no_fallback() -> None:
    """Either one's would give its token to a server it is not for."""
    config = Config(
        services={
            "hub": _github("hub"),
            "work": _github("work", "https://git.example.com"),
        },
    )
    assert config.secret_fallbacks() == {}


def test_a_passphrase_never_comes_from_the_fallback() -> None:
    drive = LocalVolume(
        slug="drive",
        path="/mnt/drive",
        mount=UdisksMountConfig(
            device_uuid="5941f273-f73c-44c5-a3ef-fae7248db1b6",
            encryption=LuksEncryptionConfig(passphrase_id="token"),
        ),
    )
    config = Config(volumes={"drive": drive}, services={"hub": _github("hub")})
    assert config.secret_fallbacks() == {}
