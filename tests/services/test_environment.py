"""Tests for the variables that give a service's tool the setup nbkp has."""

import csv
from pathlib import Path

import pytest
from pydantic import SecretStr

from nbkp.config import (
    Config,
    CredentialId,
    DatabaseService,
    DatabaseSyncConfig,
    ForgejoService,
    GithubService,
    GitlabService,
    LocalVolume,
    RcloneService,
    RcloneSyncConfig,
    RemoteVolume,
    ResticService,
    ResticSyncConfig,
    Service,
    ServiceSlug,
    SshEndpoint,
    SyncConfig,
    SyncEndpoint,
    UdisksMountConfig,
)
from nbkp.services import (
    SERVICE_VARIABLES,
    Secret,
    SecretCommand,
    Variables,
    build_variables,
    find_only_host,
    find_repository,
    previous_variables,
    resolve_variables,
    without_previous,
)

_HOME = Path("/home/me")
_ID = CredentialId("my id")


@pytest.mark.parametrize(
    ("service", "expected"),
    [
        (
            RcloneService(
                slug="s",
                type="rclone",
                remote="cloud",
                config_file="~/.config/nbkp/rclone.conf",
                credential_id=_ID,
            ),
            {
                "RCLONE_CONFIG": "/home/me/.config/nbkp/rclone.conf",
                "RCLONE_PASSWORD_COMMAND": SecretCommand(_ID),
            },
        ),
        (RcloneService(slug="s", type="rclone", remote="cloud"), {}),
        (
            ResticService(
                slug="s",
                type="restic",
                repository="s3:https://s3.example.com/b",
                credential_id=_ID,
                credentials={"AWS_ACCESS_KEY_ID": CredentialId("key")},
            ),
            {
                "RESTIC_REPOSITORY": "s3:https://s3.example.com/b",
                "AWS_ACCESS_KEY_ID": Secret(CredentialId("key")),
                "RESTIC_PASSWORD": Secret(_ID),
            },
        ),
        (
            GithubService(slug="s", type="github", credential_id=_ID),
            {"GH_HOST": "github.com", "GH_TOKEN": Secret(_ID)},
        ),
        (
            GithubService(
                slug="s",
                type="github",
                url="https://git.example.com",
                credential_id=_ID,
            ),
            {"GH_HOST": "git.example.com", "GH_ENTERPRISE_TOKEN": Secret(_ID)},
        ),
        (GithubService(slug="s", type="github"), {"GH_HOST": "github.com"}),
        (
            GitlabService(
                slug="s",
                type="gitlab",
                url="https://git.example.com:8443",
                credential_id=_ID,
            ),
            {"GITLAB_HOST": "git.example.com:8443", "GITLAB_TOKEN": Secret(_ID)},
        ),
        (GitlabService(slug="s", type="gitlab"), {"GITLAB_HOST": "gitlab.com"}),
        (
            ForgejoService(
                slug="s",
                type="forgejo",
                url="https://codeberg.org",
                credential_id=_ID,
            ),
            {"GITEA_INSTANCE_URL": "https://codeberg.org", "GITEA_TOKEN": Secret(_ID)},
        ),
        (
            DatabaseService(
                slug="s",
                type="postgresql",
                host="db",
                port=5433,
                user="backup",
                credential_id=_ID,
            ),
            {
                "PGHOST": "db",
                "PGPORT": "5433",
                "PGUSER": "backup",
                "PGPASSWORD": Secret(_ID),
            },
        ),
        (
            DatabaseService(slug="s", type="mariadb", host="db", credential_id=_ID),
            {"MYSQL_PWD": Secret(_ID)},
        ),
    ],
)
def test_variables_hold_what_nbkp_knows_of_the_service(
    service: Service,
    expected: Variables,
) -> None:
    assert build_variables(service, _HOME) == expected


def test_resolved_password_command_is_quoted_as_rclone_reads_it() -> None:
    command = ["/my tools/nbkp", "--config", 'a"b', "--"]

    values = resolve_variables(
        {"A": "plain", "B": Secret(_ID), "C": SecretCommand(_ID)},
        lambda credential_id: SecretStr(f"secret of {credential_id}"),
        command,
    )

    assert values["A"] == "plain"
    assert values["B"] == "secret of my id"
    assert next(csv.reader([values["C"]], delimiter=" ")) == [*command, "my id"]


class TestPreviousVariables:
    def test_only_what_nbkp_set_is_left_out(self) -> None:
        environ = {"PGHOST": "db", "PGUSER": "me", SERVICE_VARIABLES: "PGHOST"}

        assert without_previous(environ) == {"PGUSER": "me"}

    def test_a_shell_never_gets_what_is_no_name(self) -> None:
        environ = {SERVICE_VARIABLES: "PGHOST,$(reboot),A;B,,my_key"}

        assert previous_variables(environ) == ("PGHOST", "my_key")


_DATABASE = DatabaseService(slug="s", type="postgresql")
_RCLONE = RcloneService(slug="s", type="rclone", remote="cloud")


def _sends_file(service: Service) -> bool:
    return isinstance(service, RcloneService) and service.send_config_file


def _config(service: Service, *volumes: str) -> Config:
    def sync(slug: str) -> SyncConfig:
        if isinstance(service, DatabaseService):
            return DatabaseSyncConfig(
                slug=slug,
                type="database",
                source="s",
                destination=slug,
            )
        return RcloneSyncConfig(
            slug=slug,
            type="rclone",
            destination="s",
            source=slug,
            path=slug,
            allow_remote=_sends_file(service),
        )

    return Config(
        ssh_endpoints={"nas": SshEndpoint(slug="nas", host="nas.example.com")},
        volumes={
            "here": LocalVolume(slug="here", path="/here"),
            "there": RemoteVolume(slug="there", ssh_endpoint="nas", path="/there"),
        },
        services={"s": service},
        sync_endpoints={v: SyncEndpoint(slug=v, volume=v) for v in volumes},
        syncs={v: sync(v) for v in volumes},
    )


@pytest.mark.parametrize("service", [_RCLONE, _DATABASE])
@pytest.mark.parametrize(
    ("volumes", "expected"),
    [
        ((), None),
        (("here",), None),
        (("here", "there"), None),
        (("there",), "nas"),
    ],
)
def test_service_is_for_a_host_when_only_its_syncs_use_it(
    service: Service,
    volumes: tuple[str, ...],
    expected: str | None,
) -> None:
    assert find_only_host(_config(service, *volumes), ServiceSlug("s")) == expected


def test_rclone_configuration_that_is_sent_is_right_here() -> None:
    service = RcloneService(
        slug="s",
        type="rclone",
        remote="cloud",
        config_file="~/rclone.conf",
        credential_id=_ID,
        send_config_file=True,
    )

    assert find_only_host(_config(service, "there"), ServiceSlug("s")) is None


def test_a_forge_is_the_same_from_every_host() -> None:
    config = Config(services={"s": GitlabService(slug="s", type="gitlab")})

    assert find_only_host(config, ServiceSlug("s")) is None


@pytest.mark.parametrize(
    ("repository", "expected"),
    [("rclone:drive:r", "nas"), ("s3:https://s3/b", None)],
)
def test_a_repository_in_a_bucket_is_the_same_from_every_host(
    repository: str,
    expected: str | None,
) -> None:
    config = Config(
        ssh_endpoints={"nas": SshEndpoint(slug="nas", host="nas.local")},
        volumes={"v": RemoteVolume(slug="v", ssh_endpoint="nas", path="/v")},
        services={
            "s": ResticService(
                slug="s",
                type="restic",
                repository=repository,
                credential_id=_ID,
            ),
        },
        sync_endpoints={"data": SyncEndpoint(slug="data", volume="v")},
        syncs={
            "a": ResticSyncConfig(
                slug="a",
                destination="s",
                source="data",
                allow_remote=True,
            ),
        },
    )
    assert find_only_host(config, ServiceSlug("s")) == expected


@pytest.mark.parametrize(
    ("path", "expected"),
    [("/v", "/v/drive/repository"), (None, None)],
)
def test_a_repository_on_a_volume_is_found_when_its_path_is_known(
    path: str | None,
    expected: str | None,
) -> None:
    """Some paths are only known once the volume is mounted."""
    config = Config(
        volumes={
            "v": LocalVolume(
                slug="v",
                path=path,
                mount=UdisksMountConfig(
                    engine="udisks",
                    device_uuid="5941f273-f73c-44c5-a3ef-fae7248db1b6",
                ),
            ),
        },
        services={
            "s": ResticService(
                slug="s",
                type="restic",
                sync_endpoint="drive",
                credential_id=_ID,
            ),
        },
        sync_endpoints={
            "drive": SyncEndpoint(slug="drive", volume="v", subdir="drive"),
        },
    )
    repository = find_repository(config, ServiceSlug("s"))

    assert repository == expected
    variables = build_variables(
        config.services[ServiceSlug("s")],
        Path("/home/me"),
        repository=repository,
    )
    assert variables.get("RESTIC_REPOSITORY") == expected
