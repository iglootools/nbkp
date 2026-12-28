"""Integration tests: dumps of real servers, on the remote host that runs them."""

import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Literal

import pytest
from pydantic import SecretStr

from nbkp.config import (
    Config,
    DatabaseService,
    DatabaseSyncConfig,
    RemoteVolume,
    SshEndpoint,
    SyncEndpoint,
)
from nbkp.remote.resolution import resolve_all_endpoints
from nbkp.remote.testkit.constants import REMOTE_BACKUP_PATH
from nbkp.syncengine.database.engine import check_service, dump, inconsistent_dumps
from nbkp.syncengine.service import ServiceAnswer, ServiceState
from tests._storage_fixtures import ssh_run

_PASSWORD = "p#a\"s\\w'd"
# Outside the backup directory, which is emptied after every test.
_SERVERS = "/home/testuser/server"
_POSTGRES_PORT = 5544
_MARIADB_PORT = 3344

# Each starts by removing what an earlier run left: not every runtime starts afresh.
_START_POSTGRES = r"""
set -eu
rm -rf "$1" "$1".*
bin=$(ls -d /usr/lib/postgresql/*/bin)
printf '%s\n' "$2" >"$1.pw"
"$bin/initdb" -D "$1" -U me -A scram-sha-256 --pwfile="$1.pw" >/dev/null
"$bin/pg_ctl" -D "$1" -w -o "-p $3 -k /tmp" -l "$1.log" start >/dev/null
export PGPASSWORD="$2" PGHOST=127.0.0.1 PGPORT="$3" PGUSER=me
psql -Xqd postgres -c 'create database "my app"' -c 'create role reader'
psql -Xqd "my app" -c 'create table t (a int)' -c 'insert into t values (42)'
"""

_START_MARIADB = r"""
set -eu
rm -rf "$1" "$1".*
mariadb-install-db --no-defaults --datadir="$1" --skip-test-db \
  --auth-root-authentication-method=normal >/dev/null 2>&1
nohup /usr/sbin/mariadbd --no-defaults --skip-name-resolve --datadir="$1" \
  --socket="$1.sock" --port="$3" --pid-file="$1.pid" >"$1.log" 2>&1 </dev/null &
for _ in $(seq 60); do
  mariadb-admin --no-defaults --socket="$1.sock" -u root ping >/dev/null 2>&1 && break
  sleep 0.5
done
printf '%s\n' "$2" >"$1.sql"
mariadb --no-defaults --socket="$1.sock" -u root <"$1.sql"
"""

_MARIADB_SETUP = r"""
create user me@'%' identified by 'p#a"s\\w''d';
grant all on *.* to me@'%';
create database `my app`;
use `my app`;
create table t (a int) engine = innodb;
insert into t values (42);
create procedure p () select 1;
create table old (a int) engine = myisam;
"""


@pytest.fixture(scope="module")
def postgres(storage_endpoint: SshEndpoint) -> Iterator[None]:
    data = f"{_SERVERS}-postgres"
    ssh_run(
        storage_endpoint,
        ["sh", "-c", _START_POSTGRES, "sh", data, _PASSWORD, str(_POSTGRES_PORT)],
    )
    yield
    stop = 'kill -INT "$(head -n 1 "$1/postmaster.pid")"'
    ssh_run(storage_endpoint, ["sh", "-c", stop, "sh", data])


@pytest.fixture(scope="module")
def mariadb(storage_endpoint: SshEndpoint) -> Iterator[None]:
    data = f"{_SERVERS}-mariadb"
    ssh_run(
        storage_endpoint,
        ["sh", "-c", _START_MARIADB, "sh", data, _MARIADB_SETUP, str(_MARIADB_PORT)],
    )
    yield
    ssh_run(storage_endpoint, ["sh", "-c", 'kill "$(cat "$1.pid")"', "sh", data])


class _Setup:
    """A sync of one server into a directory of the storage host."""

    def __init__(
        self,
        server: SshEndpoint,
        volume: RemoteVolume,
        name: str,
        service: DatabaseService,
        *databases: str,
    ) -> None:
        self.directory = f"{REMOTE_BACKUP_PATH}/{name}"
        self._server = server
        self.sync = DatabaseSyncConfig(
            slug="s",
            service="db",
            destination="dumps",
            databases=list(databases),
            allow_remote=True,
        )
        self.config = Config(
            ssh_endpoints={server.slug: server},
            volumes={volume.slug: volume},
            services={"db": service},
            sync_endpoints={
                "dumps": SyncEndpoint(slug="dumps", volume=volume.slug, subdir=name),
            },
            syncs={"s": self.sync},
        )
        ssh_run(server, ["mkdir", "-p", self.directory])

    def dump(self, *, dry_run: bool = False) -> subprocess.CompletedProcess[str]:
        return dump(
            self.sync,
            self.config,
            dry_run=dry_run,
            resolved_endpoints=resolve_all_endpoints(self.config),
            credential_fn=lambda _: SecretStr(_PASSWORD),
        )

    def check(self, password: str = _PASSWORD) -> ServiceAnswer:
        return check_service(
            self.sync,
            self.config,
            resolve_all_endpoints(self.config),
            credential_fn=lambda _: SecretStr(password),
        )

    def files(self) -> list[str]:
        return ssh_run(self._server, ["ls", "-A", self.directory]).stdout.splitlines()

    def read(self, *cmd: str) -> str:
        return ssh_run(self._server, [*cmd]).stdout


def _service(
    database_type: Literal["postgresql", "mysql", "mariadb"],
    port: int,
) -> DatabaseService:
    return DatabaseService(
        slug="db",
        type=database_type,
        host="127.0.0.1",
        port=port,
        user="me",
        credential_id="p",
    )


@pytest.mark.usefixtures("postgres")
def test_every_postgresql_database_is_dumped_with_the_roles(
    tmp_path: Path,
    storage_endpoint: SshEndpoint,
    remote_backup_volume: RemoteVolume,
) -> None:
    setup = _Setup(
        storage_endpoint,
        remote_backup_volume,
        tmp_path.name,
        _service("postgresql", _POSTGRES_PORT),
    )

    assert setup.check() == ServiceAnswer()
    preview = setup.dump(dry_run=True)
    assert preview.returncode == 0, preview.stdout
    assert setup.files() == []
    result = setup.dump()

    assert result.returncode == 0, result.stdout
    assert _PASSWORD not in result.stdout
    assert setup.files() == ["my app.dump", "postgres.dump", "roles.sql"]
    restored = setup.read("pg_restore", "-f", "-", f"{setup.directory}/my app.dump")
    assert "\n42\n" in restored
    assert "CREATE ROLE reader" in setup.read("cat", f"{setup.directory}/roles.sql")


@pytest.mark.usefixtures("mariadb")
@pytest.mark.parametrize("database_type", ["mariadb", "mysql"])
def test_every_mariadb_database_is_dumped(
    tmp_path: Path,
    storage_endpoint: SshEndpoint,
    remote_backup_volume: RemoteVolume,
    database_type: Literal["mysql", "mariadb"],
) -> None:
    """Debian installs MariaDB's tools under the names of MySQL's too."""
    setup = _Setup(
        storage_endpoint,
        remote_backup_volume,
        tmp_path.name,
        _service(database_type, _MARIADB_PORT),
    )

    assert setup.check() == ServiceAnswer()
    result = setup.dump()

    assert result.returncode == 0, result.stdout
    assert _PASSWORD not in result.stdout
    assert setup.files() == ["my app.sql"]
    text = setup.read("cat", f"{setup.directory}/my app.sql")
    assert "(42)" in text
    assert "PROCEDURE `p`" in text
    assert inconsistent_dumps(result.stdout) == ("my app",)


@pytest.mark.usefixtures("postgres", "mariadb")
@pytest.mark.parametrize(
    ("service", "detail"),
    [
        (_service("postgresql", _POSTGRES_PORT), "password authentication failed"),
        (_service("mariadb", _MARIADB_PORT), "Access denied"),
    ],
)
def test_a_wrong_password_is_a_refusal_and_a_silent_port_is_not(
    tmp_path: Path,
    storage_endpoint: SshEndpoint,
    remote_backup_volume: RemoteVolume,
    service: DatabaseService,
    detail: str,
) -> None:
    def setup(service: DatabaseService) -> _Setup:
        return _Setup(
            storage_endpoint,
            remote_backup_volume,
            tmp_path.name,
            service,
        )

    refused = setup(service).check("wrong")
    assert refused.state is ServiceState.REFUSED
    assert detail in refused.detail
    silent = service.model_copy(update={"port": 1})
    assert setup(silent).check().state is ServiceState.NO_ANSWER


@pytest.mark.usefixtures("postgres")
def test_a_database_that_does_not_exist_does_not_stop_the_others(
    tmp_path: Path,
    storage_endpoint: SshEndpoint,
    remote_backup_volume: RemoteVolume,
) -> None:
    # The first would name another server, were it not given to the tool as a name only.
    setup = _Setup(
        storage_endpoint,
        remote_backup_volume,
        tmp_path.name,
        _service("postgresql", _POSTGRES_PORT),
        "host=nowhere.invalid",
        "my app",
    )

    result = setup.dump()

    assert result.returncode == 1
    assert 'database "host=nowhere.invalid" does not exist' in result.stdout
    assert "Not dumped:\nhost=nowhere.invalid\n" in result.stdout
    assert setup.files() == ["my app.dump", "roles.sql"]
