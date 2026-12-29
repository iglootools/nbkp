"""The config model of a database sync."""

from typing import Annotated, Literal, override

from pydantic import Field, model_validator

from nbkp.config.protocol.errors import ConfigValidationErrorKind, config_error
from nbkp.config.protocol.slugs import ServiceSlug, SyncEndpointSlug
from nbkp.config.protocol.sync_base import ServiceSyncConfig


class DatabaseSyncConfig(ServiceSyncConfig):
    """
    A sync that dumps databases, each into a file of its own.

    They are those of a server, a service, or SQLite files below a source endpoint.
    """

    type: Literal["database"] = Field(
        default="database",
        description="What moves the data: the dump tools of the database",
    )
    service: ServiceSlug | None = Field(
        default=None,
        min_length=1,
        description=(
            "Slug of the `services` entry of the server. Give this or `source`"
        ),
    )
    source: SyncEndpointSlug | None = Field(
        default=None,
        min_length=1,
        description="Sync endpoint that holds SQLite files",
    )
    databases: list[Annotated[str, Field(pattern=r"^[^\x00-\x1f\x7f]+$")]] = Field(
        default_factory=list,
        description=(
            "Names of the databases to dump. Without any, every one the user may"
            " connect to, except those of the server itself. For SQLite, the paths of"
            " the files below `source`, which must be listed"
        ),
    )
    roles: bool = Field(
        default=True,
        description=(
            "PostgreSQL only: also dump the roles and tablespaces, which are in no"
            " database. It takes a superuser, or a user with `pg_read_all_data`"
        ),
    )
    destination: SyncEndpointSlug = Field(
        ...,
        min_length=1,
        description="Sync endpoint the dumps go into",
    )

    @property
    @override
    def service_types(self) -> tuple[str, ...]:
        return ("postgresql", "mysql", "mariadb")

    @property
    @override
    def reads_in_place_snapshots(self) -> bool:
        """
        Return ``False``: SQLite's own tool reads a database that is in use safely.

        A clone of its files is not taken at one instant, so what it holds may not be a
        whole database. And SQLite cannot open every database in a read-only snapshot.
        """
        return False

    @model_validator(mode="after")
    def validate_databases(self) -> DatabaseSyncConfig:
        """Check that the sync says what to dump, and each dump stays in its place."""
        if (self.source is None) == (self.service is None) or (
            self.source is not None and not self.databases
        ):
            raise config_error(
                ConfigValidationErrorKind.DATABASE_WHAT_TO_DUMP,
                sync=self.slug,
            )
        for name in self.databases:
            segments = name.split("/")
            if (
                {"", ".", ".."} & {*segments}
                if self.source is not None
                else len(segments) > 1 or name.startswith(".")
            ):
                raise config_error(
                    ConfigValidationErrorKind.INVALID_DATABASE_NAME,
                    name=name,
                    is_file=self.source is not None,
                )
        return self
