"""Dumping databases into a sync endpoint, with the tools of each database."""

import subprocess
from collections.abc import Callable
from typing import Literal

from nbkp.config import Config, DatabaseService, DatabaseSyncConfig
from nbkp.credentials import CredentialFn, no_credential_fn
from nbkp.remote.dispatch import VolumeCommandRunner, run_on_volume
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.remote.errors import ssh_connection_errors
from nbkp.syncengine.host import host_suffix, host_volume, run_on_host
from nbkp.syncengine.paths import resolve_destination_path, resolve_source_path
from nbkp.syncengine.process import ProcessRunner, run_local_process
from nbkp.syncengine.script import script_command
from nbkp.syncengine.service import SERVICE_READY, ServiceAnswer, ServiceState

_PACKAGE = "nbkp.syncengine.database"

type _DatabaseType = Literal["postgresql", "mysql", "mariadb", "sqlite"]

_PROGRAMS: dict[_DatabaseType, tuple[str, ...]] = {
    "postgresql": ("pg_dump", "pg_dumpall", "psql", "pg_isready"),
    "mysql": ("mysqldump", "mysql"),
    "mariadb": ("mariadb-dump", "mariadb"),
    "sqlite": ("sqlite3",),
}

# What check.sh exits with when no server answers.
_NO_ANSWER_EXIT_CODE = 3

# As dump.sh words it, in lines of their own.
_INCONSISTENT_PREFIX = "not consistent: "


def _service(sync: DatabaseSyncConfig, config: Config) -> DatabaseService | None:
    return (
        config.service_of(sync, DatabaseService)
        if config.service_slug(sync) is not None
        else None
    )


def _password_variable(service: DatabaseService) -> str:
    """Return the variable that the tools of *service* read the password from."""
    return "PGPASSWORD" if service.type == "postgresql" else "MYSQL_PWD"


def _address(service: DatabaseService | None) -> tuple[str, str, str]:
    """Return the host, port and user as the scripts take them, "" for a default."""
    return (
        (
            service.host or "",
            str(service.port) if service.port is not None else "",
            service.user or "",
        )
        if service is not None
        else ("", "", "")
    )


def required_programs(sync: DatabaseSyncConfig, config: Config) -> tuple[str, ...]:
    """Return the dump tools of the database, and the client that lists databases."""
    service = _service(sync, config)
    return _PROGRAMS[service.type if service is not None else "sqlite"]


def connect_command(sync: DatabaseSyncConfig, config: Config) -> list[str]:
    """Return the command that lists the databases of the server, to try by hand."""
    service = config.service_of(sync, DatabaseService)
    user = "username" if service.type == "postgresql" else "user"
    address = [
        f"--{name}={value}"
        for name, value in zip(("host", "port", user), _address(service), strict=True)
        if value
    ]
    if service.type == "postgresql":
        return ["psql", *address, "--list", "postgres"]
    password = ["--password"] if service.credential_id is not None else []
    return [service.type, *address, *password, "--execute=show databases"]


def _source_path(sync: DatabaseSyncConfig, config: Config) -> str:
    source = config.source_endpoint(sync)
    return (
        resolve_source_path(config.volumes[source.volume], source)
        if source is not None
        else ""
    )


def describe_dump(
    sync: DatabaseSyncConfig,
    config: Config,
    *,
    resolved_endpoints: ResolvedEndpoints,
    dest_suffix: str | None = None,
) -> tuple[str, ...]:
    """
    Return what a run dumps, and where, in a line for a person.

    The command itself carries a whole script, and would tell nobody anything.
    """
    service = _service(sync, config)
    names = ", ".join(sync.databases)
    if service is None:
        what = f"the SQLite databases {names} below {_source_path(sync, config)}"
    else:
        what = f"{names or 'every database'} of {service.type} {service.address}"
    destination = resolve_destination_path(sync.destination, config, dest_suffix)
    host = host_suffix(sync, config, resolved_endpoints)
    return (f"dump {what} into {destination}{host}",)


def dump(
    sync: DatabaseSyncConfig,
    config: Config,
    *,
    dry_run: bool = False,
    dest_suffix: str | None = None,
    on_output: Callable[[str], None] | None = None,
    resolved_endpoints: ResolvedEndpoints,
    credential_fn: CredentialFn = no_credential_fn,
    run_process: ProcessRunner = run_local_process,
) -> subprocess.CompletedProcess[str]:
    """
    Dump the databases of *sync* into its destination, each into a file of its own.

    The tools run on the host that holds the endpoints. *dest_suffix* is where a
    snapshot mode has them write. *dry_run* only lists the databases.

    Raises the :class:`~nbkp.credentials.CredentialError` of a password that cannot be
    retrieved, before anything runs.
    """
    service = _service(sync, config)
    database_type: _DatabaseType = service.type if service is not None else "sqlite"
    return run_on_host(
        script_command(
            _PACKAGE,
            "dump.sh",
            "preview" if dry_run else "run",
            database_type,
            resolve_destination_path(sync.destination, config, dest_suffix),
            _source_path(sync, config),
            *_address(service),
            "yes" if sync.roles and database_type == "postgresql" else "no",
            *sync.databases,
        ),
        host_volume(sync, config),
        on_output=on_output,
        resolved_endpoints=resolved_endpoints,
        secrets=(
            {_password_variable(service): credential_fn(credential_id)}
            if service is not None
            and (credential_id := service.credential_id) is not None
            else {}
        ),
        run_process=run_process,
    )


def inconsistent_dumps(output: str) -> tuple[str, ...]:
    """Return the databases that :func:`dump` says in *output* may have moved on."""
    return tuple(
        line.removeprefix(_INCONSISTENT_PREFIX)
        for line in output.splitlines()
        if line.startswith(_INCONSISTENT_PREFIX)
    )


def check_service(
    sync: DatabaseSyncConfig,
    config: Config,
    resolved_endpoints: ResolvedEndpoints,
    *,
    credential_fn: CredentialFn | None,
    run: VolumeCommandRunner = run_on_volume,
) -> ServiceAnswer:
    """
    Return whether the server lets nbkp in, as seen from the host that will dump.

    When it has a password and there is no *credential_fn* to get it, nothing is asked,
    and the service passes for ready. So it does for SQLite, which has no server.
    """
    service = _service(sync, config)
    if service is None or (service.credential_id is not None and credential_fn is None):
        return SERVICE_READY
    password = (
        credential_fn(service.credential_id)
        if service.credential_id is not None and credential_fn is not None
        else None
    )
    try:
        result = run(
            script_command(
                _PACKAGE,
                "check.sh",
                service.type,
                *_address(service),
                sync.databases[0] if sync.databases else "postgres",
                _password_variable(service) if password is not None else "",
            ),
            host_volume(sync, config),
            resolved_endpoints,
            stdin=(
                f"{password.get_secret_value()}\n" if password is not None else None
            ),
            idempotent=True,
        )
    except ssh_connection_errors():
        return ServiceAnswer(ServiceState.NO_ANSWER)
    match result.returncode:
        case 0:
            return SERVICE_READY
        case code if code == _NO_ANSWER_EXIT_CODE:
            return ServiceAnswer(ServiceState.NO_ANSWER)
        case _:
            return ServiceAnswer(
                ServiceState.REFUSED,
                next(iter(result.stdout.strip().splitlines()), ""),
            )
