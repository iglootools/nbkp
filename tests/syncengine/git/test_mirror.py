"""Tests for the git engine: what a plan says, and what it needs."""

import pytest

from nbkp.config import (
    Config,
    GitSyncConfig,
    RemoteVolume,
    SshEndpoint,
    SyncEndpoint,
)
from nbkp.remote.resolution import resolve_all_endpoints
from nbkp.syncengine.git.mirror import (
    describe_mirroring,
    required_programs,
    server_urls,
)
from nbkp.syncengine.git.repositories import MirrorNoteKind, parse_notes


def _sync(*repositories: str) -> GitSyncConfig:
    return GitSyncConfig(
        slug="s",
        destination="mirrors",
        repositories=list(repositories),
    )


def test_a_plan_names_each_mirror_and_its_host() -> None:
    sync = _sync("https://example.com/a", "git@example.com:b")
    config = Config(
        ssh_endpoints={"nas": SshEndpoint(slug="nas", host="nas.local")},
        volumes={"v": RemoteVolume(slug="v", ssh_endpoint="nas", path="/srv")},
        sync_endpoints={"mirrors": SyncEndpoint(slug="mirrors", volume="v")},
        syncs={"s": sync},
    )

    lines = describe_mirroring(
        sync,
        config,
        resolved_endpoints=resolve_all_endpoints(config),
        dest_suffix="staging",
    )

    assert lines == (
        "mirror https://example.com/a into /srv/staging/example.com/a.git on nas.local",
        "mirror git@example.com:b into /srv/staging/example.com/b.git on nas.local",
    )


@pytest.mark.parametrize(
    ("url", "programs"),
    [
        ("https://example.com/a", ("git",)),
        ("git@example.com:a", ("git", "ssh")),
        ("ssh://example.com/a", ("git", "ssh")),
        ("/srv/a", ("git",)),
    ],
)
def test_ssh_is_only_needed_for_a_url_that_uses_it(
    url: str,
    programs: tuple[str, ...],
) -> None:
    assert required_programs(_sync(url)) == programs


def test_each_server_is_asked_once_and_the_host_itself_never() -> None:
    sync = _sync(
        "https://a.com/1",
        "https://a.com/2",
        "https://a.com:8443/3",
        "/srv/4",
        "git@a.com:5",
    )
    assert server_urls(sync) == (
        "https://a.com/1",
        "https://a.com:8443/3",
        "git@a.com:5",
    )


def test_what_a_run_says_of_a_mirror_is_read_from_its_output() -> None:
    output = (
        "updating a.git\n"
        "no LFS files in a.git, as git-lfs is not installed\n"
        "kept b c.git, which the sync no longer mirrors\n"
        "kept d.git, which the sync no longer mirrors\n"
    )
    assert parse_notes(output) == {
        MirrorNoteKind.KEPT: ("b c.git", "d.git"),
        MirrorNoteKind.LFS_NOT_INSTALLED: ("a.git",),
    }
