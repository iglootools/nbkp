"""What the syncs that back up to an encrypted repository have in common."""

from typing import override

from pydantic import Field

from nbkp.config.protocol.ends import Repository
from nbkp.config.protocol.slugs import ServiceSlug, SyncEndpointSlug
from nbkp.config.protocol.subdir import Subdir
from nbkp.config.protocol.sync_base import ServiceSyncConfig
from nbkp.config.protocol.system_files import SystemFilters, every_preset

REPOSITORY_DIR = "repository"
"""Where a repository is, below the sync endpoint that holds it.

Not the endpoint itself: the sentinel is there, and Borg wants an empty directory."""


class RepositorySyncConfig(ServiceSyncConfig):
    """
    A sync that adds a snapshot of a sync endpoint to an encrypted repository.

    The repository is a ``RepositoryService``, which says what counts as one.
    """

    source: SyncEndpointSlug = Field(
        ...,
        min_length=1,
        description="Sync endpoint to back up",
    )
    destination: ServiceSlug = Field(
        ...,
        min_length=1,
        description="Service that is the repository",
    )
    source_subdir: Subdir = Field(
        default=None,
        description=(
            "Directory of `source` to back up, rather than all of it. The snapshots"
            " hold what is in it, without its path, and `exclude` starts from it"
        ),
    )
    system_filters: SystemFilters = Field(default_factory=every_preset)

    @property
    @override
    def keeps_history(self) -> bool:
        return True

    @override
    def end_on(self, service: ServiceSlug) -> Repository:
        """Return the repository that *service* is."""
        return Repository(service)
