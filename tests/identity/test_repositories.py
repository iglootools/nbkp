"""What `lock` and the checks before a run do about encrypted repositories."""

import json
from subprocess import CompletedProcess

import pytest

from nbkp.config import (
    REPOSITORY_DIR,
    CredentialId,
    CredentialProvider,
    Repository,
    ResticService,
    ResticSyncConfig,
    ServiceSlug,
    SyncEndpointSlug,
    Volume,
    passphrase_env_var,
)
from nbkp.remote.endpoints import ResolvedEndpoints
from tests.fakes import FakeCommandRunner, completed
from tests.identity.places import PlacesSetup, run_with
from tests.preflight.fake_hosts import healthy_host

_BUCKET = "s3:https://s3.example.com/bucket/docs"
_ID, _OTHER_ID = "90af9a3fe7" + "b" * 54, "5d0c1f7b2e" + "0" * 54
_REPOSITORY = Repository(ServiceSlug("vault"))


class FakeRestic:
    """
    Stands for restic, with the id of the repository at each address.

    Mutable by necessity, as a repository can be replaced.
    """

    def __init__(self, **ids: str) -> None:
        """Start with the repositories *ids*."""
        self.ids = ids
        host = FakeCommandRunner().on(
            *("restic", "version"),
            returns=completed(stdout="restic 0.18.0 compiled with go1.24\n"),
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
        found = next((self.ids[arg] for arg in cmd if arg in self.ids), None)
        if found is not None:
            return completed(stdout=json.dumps({"version": 2, "id": found}))
        return self._others(
            cmd,
            volume,
            resolved_endpoints,
            stdin=stdin,
            idempotent=idempotent,
        )


@pytest.fixture
def restic(setup: PlacesSetup) -> FakeRestic:
    """Back up ``docs`` to a repository in a bucket."""
    setup.init_all()
    _use(setup, _service(repository=_BUCKET), docs="docs")
    setup.environ = {passphrase_env_var(CredentialId("password")): "secret"}
    setup.run = restic = FakeRestic(**{_BUCKET: _ID})
    return restic


def _service(**place: str) -> ResticService:
    return ResticService.model_validate(
        {"slug": "vault", "type": "restic", "credential-id": "password", **place},
    )


def _use(setup: PlacesSetup, service: ResticService, **sources: str) -> None:
    """Back up each of *sources*, by sync, to *service*."""
    setup.config = setup.config.model_copy(
        update={
            "credential_provider": CredentialProvider.ENV,
            "services": {service.slug: service},
            "syncs": {
                slug: ResticSyncConfig(slug=slug, source=source, destination="vault")
                for slug, source in sources.items()
            },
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


def test_the_lock_has_an_id_next_to_the_one_that_restic_gave(
    setup: PlacesSetup,
    restic: FakeRestic,
) -> None:
    del restic
    assert _errors(setup) == {}

    assert "docs: vault: new" in _locked(setup)

    locked = setup.lock.repositories[_REPOSITORY]
    assert locked.repository_id == _ID
    assert locked.sources == (setup.endpoint_id("docs"),)
    assert "vault, as the lock has it" in _locked(setup)
    assert setup.lock.repositories[_REPOSITORY] == locked


@pytest.mark.parametrize("accepted", [("--service", "vault"), ("--sync", "docs")])
def test_another_repository_stops_its_sync_until_it_is_accepted(
    setup: PlacesSetup,
    restic: FakeRestic,
    accepted: tuple[str, str],
) -> None:
    _locked(setup)
    before = setup.lock
    restic.ids[_BUCKET] = _OTHER_ID

    assert _errors(setup) == {"docs": ["service-id-conflict"]}
    refused = setup.record()
    assert refused.exit_code == 1
    assert f"its id is {_OTHER_ID}" in refused.output
    assert setup.lock == before

    assert setup.record(*accepted).exit_code == 0
    locked = setup.lock.repositories[_REPOSITORY]
    assert locked.repository_id == _OTHER_ID
    assert locked.id == before.repositories[_REPOSITORY].id
    assert locked.sources == before.repositories[_REPOSITORY].sources
    assert _errors(setup) == {}


def test_a_repository_can_have_backups_of_several_sources(
    setup: PlacesSetup,
    restic: FakeRestic,
) -> None:
    del restic
    _locked(setup)
    _use(setup, _service(repository=_BUCKET), docs="docs", photos="photos")
    _locked(setup)
    assert len(setup.lock.repositories[_REPOSITORY].sources) == 2

    # Without the sync of docs, its source is left over.
    _use(setup, _service(repository=_BUCKET), photos="photos")
    assert setup.record().exit_code == 1
    assert setup.record("--prune").exit_code == 0
    sources = setup.lock.repositories[_REPOSITORY].sources
    assert sources == (setup.endpoint_id("photos"),)


def test_two_services_of_one_repository_have_one_id(
    setup: PlacesSetup,
    restic: FakeRestic,
) -> None:
    _locked(setup)
    other = "sftp:nas:/srv/docs"
    restic.ids[other] = _ID
    second = _service(repository=other).model_copy(update={"slug": "vault-again"})
    sync = ResticSyncConfig(slug="photos", source="photos", destination=second.slug)
    setup.config = setup.config.model_copy(
        update={
            "services": {**setup.config.services, second.slug: second},
            "syncs": {**setup.config.syncs, sync.slug: sync},
        },
    )

    _locked(setup)

    assert len({entry.id for entry in setup.lock.repositories.values()}) == 1


def test_making_the_lock_again_changes_no_repository(
    setup: PlacesSetup,
    restic: FakeRestic,
) -> None:
    del restic
    _locked(setup)

    shown = setup.record("--reset", "-o", "json")

    assert json.loads(shown.stdout)["changed"] == []


def test_a_repository_on_a_drive_is_one_more_place_in_its_folder(
    setup: PlacesSetup,
    restic: FakeRestic,
) -> None:
    """Its folder has an id of its own, and the sources."""
    path = str(setup.root / "usb" / "docs" / REPOSITORY_DIR)
    restic.ids[path] = _ID
    _use(setup, _service(**{"sync-endpoint": "docs-copy"}), docs="docs")

    _locked(setup)

    assert setup.lock.repositories[_REPOSITORY].sources == ()
    copy = setup.lock.sync_endpoints[setup.endpoint("docs-copy").slug]
    assert copy.sources == (setup.endpoint_id("docs"),)

    # A drive that is away keeps what the lock has.
    (setup.root / "usb").rename(setup.root / "away")
    before = setup.lock
    assert "docs: skipped" in setup.record().output
    assert setup.lock == before


def test_a_service_that_left_the_config_is_left_over(
    setup: PlacesSetup,
    restic: FakeRestic,
) -> None:
    del restic
    _locked(setup)
    setup.config = setup.config.model_copy(update={"services": {}, "syncs": {}})

    stopped = setup.record()

    assert stopped.exit_code == 1
    assert "services vault" in stopped.output
    assert setup.record("--prune").exit_code == 0
    assert not setup.lock.repositories


def test_a_repository_that_does_not_open_is_not_recorded(
    setup: PlacesSetup,
    restic: FakeRestic,
) -> None:
    del restic.ids[_BUCKET]

    result = setup.record("--sync", "docs")

    assert result.exit_code == 1
    assert "docs: its service could not be looked at" in result.output
    assert not setup.lock.repositories


def test_a_restore_is_a_copy_of_its_repository(
    setup: PlacesSetup,
    restic: FakeRestic,
) -> None:
    """One from another repository would replace the files with those of another."""
    back = ResticSyncConfig(
        slug="back",
        source="vault",
        destination="photos-copy",
        snapshots_of="docs",
    )
    setup.config = setup.config.model_copy(update={"syncs": {"back": back}})
    _locked(setup)
    vault = setup.lock.repositories[_REPOSITORY]
    copy = setup.lock.sync_endpoints[SyncEndpointSlug("photos-copy")]
    assert copy.sources == (vault.id,)
    assert vault.sources == ()

    restic.ids[_BUCKET] = _OTHER_ID

    assert _errors(setup) == {"back": ["service-id-conflict"]}
