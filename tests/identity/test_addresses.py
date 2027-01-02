"""What `lock` and the checks before a run do about what only has an address."""

import json
from subprocess import CompletedProcess

import pytest

from nbkp.config import (
    CommandSyncConfig,
    DatabaseService,
    DatabaseSyncConfig,
    GitSyncConfig,
    RcloneService,
    RcloneSyncConfig,
    Service,
    ServiceSlug,
    SyncConfig,
    Volume,
)
from nbkp.lockfile import CloudFolder, ServiceSource
from nbkp.remote.endpoints import ResolvedEndpoints
from tests.fakes import FakeCommandRunner, completed
from tests.identity.fake_cloud import FakeCloud
from tests.identity.places import PlacesSetup, run_with
from tests.preflight.fake_hosts import healthy_host

_SHOP = ServiceSource(ServiceSlug("shop"))
_OLD = CloudFolder(ServiceSlug("cloud"), "old")


class FakeServers:
    """
    Stands for the databases and the git servers, which all answer.

    Mutable by necessity, as a server can go away.
    """

    def __init__(self) -> None:
        """Start with every server up."""
        self.offline = False
        host = FakeCommandRunner().on(
            *("rclone", "--version"),
            returns=completed(stdout="rclone v1.70.0\n"),
        )
        self._others = run_with(healthy_host(host))

    def __call__(
        self,
        cmd: list[str],
        volume: Volume,
        resolved_endpoints: ResolvedEndpoints,
        *,
        stdin: str | None = None,
        idempotent: bool = False,
    ) -> CompletedProcess[str]:
        if any(a == "postgresql" or a.startswith("https://") for a in cmd):
            # What the check of each engine ends with when nothing answers.
            return completed(3 if self.offline else 0)
        return self._others(
            cmd,
            volume,
            resolved_endpoints,
            stdin=stdin,
            idempotent=idempotent,
        )


@pytest.fixture
def servers(setup: PlacesSetup) -> FakeServers:
    """Dump the database server ``shop`` to ``docs-copy``."""
    setup.init_all()
    _use(setup, _database("db.example.com"), _dump("shop"))
    setup.run = servers = FakeServers()
    return servers


def _database(host: str, slug: str = "shop", **fields: object) -> DatabaseService:
    return DatabaseService.model_validate(
        {"slug": slug, "type": "postgresql", "host": host, "user": "backup", **fields},
    )


def _dump(service: str) -> DatabaseSyncConfig:
    return DatabaseSyncConfig(slug="dump", source=service, destination="docs-copy")


def _mirror(*urls: str) -> GitSyncConfig:
    return GitSyncConfig(slug="git", repositories=[*urls], destination="docs-copy")


def _use(setup: PlacesSetup, service: Service | None, *syncs: SyncConfig) -> None:
    setup.config = setup.config.model_copy(
        update={
            "services": {service.slug: service} if service is not None else {},
            "syncs": {sync.slug: sync for sync in syncs},
        },
    )


def _errors(setup: PlacesSetup) -> dict[str, list[str]]:
    shown = setup.invoke("preflight check", "-o", "json")
    syncs = json.loads(shown.stdout)["syncs"]
    return {s["slug"]: s["errors"] for s in syncs if s["errors"]}


def _locked(setup: PlacesSetup) -> str:
    result = setup.record()
    assert result.exit_code == 0, result.output
    return result.output


def test_a_server_gets_an_id_next_to_its_address(
    setup: PlacesSetup,
    servers: FakeServers,
) -> None:
    del servers
    assert _errors(setup) == {}

    assert "dump: shop: new" in _locked(setup)

    shop = setup.lock.service_sources[_SHOP]
    assert shop.address == "db.example.com"
    copy = setup.lock.sync_endpoints[setup.endpoint("docs-copy").slug]
    assert copy.sources == (shop.id,)
    before = setup.lock
    _locked(setup)
    assert setup.lock == before


@pytest.mark.parametrize("accepted", [("--service", "shop"), ("--sync", "dump")])
def test_another_address_stops_the_sync_until_it_is_accepted(
    setup: PlacesSetup,
    servers: FakeServers,
    accepted: tuple[str, str],
) -> None:
    """The service keeps its id, and so its backups are still of it."""
    del servers
    _locked(setup)
    before = setup.lock
    _use(setup, _database("db2.example.com", port=5433), _dump("shop"))

    assert _errors(setup) == {"dump": ["service-id-conflict"]}
    refused = setup.record()
    assert refused.exit_code == 1
    assert "was at db.example.com before" in refused.output
    assert setup.lock == before

    result = setup.record(*accepted)
    assert result.exit_code == 0, result.output
    shop = setup.lock.service_sources[_SHOP]
    assert shop.address == "db2.example.com:5433"
    assert shop.id == before.service_sources[_SHOP].id
    assert setup.lock.sync_endpoints == before.sync_endpoints
    assert _errors(setup) == {}


def test_another_service_as_the_source_stops_the_sync(
    setup: PlacesSetup,
    servers: FakeServers,
) -> None:
    del servers
    _locked(setup)
    _use(setup, _database("blog.example.com", slug="blog"), _dump("blog"))
    # The service that left is pruned first.
    assert "services shop" in setup.record().output
    assert setup.record("--prune").exit_code == 0

    assert setup.record().exit_code == 1
    assert list(_errors(setup)) == ["dump"]


def test_a_server_that_does_not_answer_is_not_recorded(
    setup: PlacesSetup,
    servers: FakeServers,
) -> None:
    """Its address may be a mistake."""
    servers.offline = True
    setup.record()
    assert not setup.lock.service_sources

    _use(setup, None, _mirror("https://git.example.com/a.git"))
    setup.record()
    assert not setup.lock.git_servers


def test_a_git_server_is_known_by_its_host(
    setup: PlacesSetup,
    servers: FakeServers,
) -> None:
    del servers
    _use(
        setup,
        None,
        _mirror("https://git.example.com/a.git", "https://Git.example.com/b.git"),
    )
    _locked(setup)
    (host,) = setup.lock.git_servers
    assert host == "git.example.com"

    _use(setup, None, _mirror("https://other.example.com/a.git"))
    assert "git.example.com" in setup.record().output
    assert setup.record("--prune").exit_code == 0
    assert setup.record().exit_code == 1

    assert setup.record("--sync", "git").exit_code == 0
    assert list(setup.lock.git_servers) == ["other.example.com"]


def test_what_a_command_fetches_is_not_what_another_sync_copies(
    setup: PlacesSetup,
    servers: FakeServers,
) -> None:
    del servers
    command = CommandSyncConfig(slug="mail", command=["true"], destination="docs-copy")
    _use(setup, None, command)
    _locked(setup)
    assert setup.lock.commands is not None

    _use(setup, _database("db.example.com"), _dump("shop"))

    result = setup.record()
    assert result.exit_code == 1
    assert "what a command fetches" in result.output


def test_a_folder_that_nbkp_can_only_read_is_known_by_its_address(
    setup: PlacesSetup,
    servers: FakeServers,
) -> None:
    setup.run = cloud = FakeCloud({"old": {"a.jpg": ""}}, others=servers)
    cloud.folders["moved"] = {"a.jpg": ""}
    service = RcloneService(slug="cloud", type="rclone", remote="cloud", read_only=True)
    sync = RcloneSyncConfig(
        slug="photos",
        source="cloud",
        destination="docs-copy",
        path="old",
    )
    _use(setup, service, sync)
    assert setup.init("--all").exit_code == 0
    assert cloud.id_of("old", ".nbkp-src") is None

    _locked(setup)

    folder = setup.lock.cloud_folders[_OLD]
    assert folder.address == "cloud:old"
    assert _errors(setup) == {}


def test_a_service_that_becomes_read_only_keeps_the_ids_once_accepted(
    setup: PlacesSetup,
    servers: FakeServers,
) -> None:
    """And it has to be told when nbkp can write there again."""
    setup.run = cloud = FakeCloud({"old": {"a.jpg": ""}}, others=servers)
    sync = RcloneSyncConfig(
        slug="photos",
        source="cloud",
        destination="docs-copy",
        path="old",
    )
    writable = RcloneService(slug="cloud", type="rclone", remote="cloud")
    read_only = writable.model_copy(update={"read_only": True})
    _use(setup, writable, sync)
    assert setup.init("--all").exit_code == 0
    _locked(setup)
    written = setup.lock.cloud_folders[_OLD]
    assert written.id == cloud.id_of("old", ".nbkp-src")

    _use(setup, read_only, sync)
    refused = setup.record()
    assert refused.exit_code == 1
    assert "is now read-only" in " ".join(refused.output.split())
    assert setup.record("--service", "cloud").exit_code == 0
    assert setup.lock.cloud_folders[_OLD].id == written.id

    _use(setup, writable, sync)
    _locked(setup)
    assert setup.lock.cloud_folders[_OLD].id == written.id


def test_a_dry_run_shows_the_conflict_and_writes_nothing(
    setup: PlacesSetup,
    servers: FakeServers,
) -> None:
    del servers
    _locked(setup)
    before = setup.lock
    _use(setup, _database("db2.example.com"), _dump("shop"))

    shown = setup.record("-o", "json", "--dry-run", "--service", "shop")

    assert shown.exit_code == 0
    report = json.loads(shown.stdout)
    assert report["volumes"] == []
    assert "backup" not in json.dumps(report["services"])
    assert setup.lock == before


def test_an_unknown_service_is_refused(
    setup: PlacesSetup,
    servers: FakeServers,
) -> None:
    del servers
    assert setup.record("--service", "nope").exit_code == 2
