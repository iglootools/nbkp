"""Tests for Config.orphan_* detection methods."""

from nbkp.config import (
    Config,
    LocalVolume,
    RemoteVolume,
    RsyncSyncConfig,
    SshEndpoint,
    SshEndpointSlug,
    SyncEndpoint,
    SyncEndpointSlug,
    SyncSlug,
    VolumeSlug,
)


def _minimal_config(
    ssh_endpoints: dict[SshEndpointSlug, SshEndpoint] | None = None,
    volumes: dict[str, LocalVolume | RemoteVolume] | None = None,
    sync_endpoints: dict[SyncEndpointSlug, SyncEndpoint] | None = None,
    syncs: dict[str, RsyncSyncConfig] | None = None,
) -> Config:
    return Config(
        ssh_endpoints=ssh_endpoints or {},
        volumes=volumes or {},
        sync_endpoints=sync_endpoints or {},
        syncs=syncs or {},
    )


class TestKnownLocations:
    def test_collects_from_location_field(self) -> None:
        cfg = _minimal_config(
            ssh_endpoints={
                SshEndpointSlug("a"): SshEndpoint(slug="a", host="h1", location="home"),
                SshEndpointSlug("b"): SshEndpoint(
                    slug="b",
                    host="h2",
                    location="travel",
                ),
            },
        )
        assert cfg.known_locations() == ["home", "travel"]

    def test_collects_from_locations_field(self) -> None:
        cfg = _minimal_config(
            ssh_endpoints={
                SshEndpointSlug("a"): SshEndpoint(
                    slug="a",
                    host="h1",
                    locations=["home", "office"],
                ),
            },
        )
        assert cfg.known_locations() == ["home", "office"]

    def test_locations_listed_once_when_shared(self) -> None:
        cfg = _minimal_config(
            ssh_endpoints={
                SshEndpointSlug("a"): SshEndpoint(slug="a", host="h1", location="home"),
                SshEndpointSlug("b"): SshEndpoint(
                    slug="b",
                    host="h2",
                    locations=["home", "travel"],
                ),
            },
        )
        assert cfg.known_locations() == ["home", "travel"]

    def test_empty_when_no_locations(self) -> None:
        cfg = _minimal_config(
            ssh_endpoints={
                SshEndpointSlug("a"): SshEndpoint(slug="a", host="h1"),
            },
        )
        assert cfg.known_locations() == []

    def test_empty_config(self) -> None:
        cfg = _minimal_config()
        assert cfg.known_locations() == []


class TestOrphanSshEndpoints:
    def test_all_used_by_volume(self) -> None:
        cfg = _minimal_config(
            ssh_endpoints={
                SshEndpointSlug("ep"): SshEndpoint(slug="ep", host="h"),
            },
            volumes={
                VolumeSlug("v"): RemoteVolume(
                    slug="v",
                    ssh_endpoint="ep",
                    path="/data",
                ),
            },
        )
        assert cfg.orphan_ssh_endpoints() == []

    def test_used_via_ssh_endpoints_list(self) -> None:
        cfg = _minimal_config(
            ssh_endpoints={
                SshEndpointSlug("primary"): SshEndpoint(slug="primary", host="h1"),
                SshEndpointSlug("fallback"): SshEndpoint(slug="fallback", host="h2"),
            },
            volumes={
                VolumeSlug("v"): RemoteVolume(
                    slug="v",
                    ssh_endpoint="primary",
                    ssh_endpoints=["primary", "fallback"],
                    path="/data",
                ),
            },
        )
        assert cfg.orphan_ssh_endpoints() == []

    def test_used_as_proxy_jump(self) -> None:
        cfg = _minimal_config(
            ssh_endpoints={
                SshEndpointSlug("bastion"): SshEndpoint(slug="bastion", host="jump"),
                SshEndpointSlug("target"): SshEndpoint(
                    slug="target",
                    host="h",
                    proxy_jump="bastion",
                ),
            },
            volumes={
                VolumeSlug("v"): RemoteVolume(
                    slug="v",
                    ssh_endpoint="target",
                    path="/data",
                ),
            },
        )
        assert cfg.orphan_ssh_endpoints() == []

    def test_used_as_extends_parent(self) -> None:
        cfg = Config.model_validate(
            {
                "ssh-endpoints": {
                    "base": {"host": "nas.lan", "user": "backup"},
                    "nas-wan": {"extends": "base", "host": "nas.example.com"},
                },
                "volumes": {
                    "v": {"type": "remote", "ssh-endpoint": "nas-wan", "path": "/d"},
                },
            },
        )
        assert cfg.ssh_endpoints[SshEndpointSlug("nas-wan")].extends == "base"
        assert cfg.orphan_ssh_endpoints() == []

    def test_orphan_detected(self) -> None:
        cfg = _minimal_config(
            ssh_endpoints={
                SshEndpointSlug("used"): SshEndpoint(slug="used", host="h1"),
                SshEndpointSlug("orphan"): SshEndpoint(slug="orphan", host="h2"),
            },
            volumes={
                VolumeSlug("v"): RemoteVolume(
                    slug="v",
                    ssh_endpoint="used",
                    path="/data",
                ),
            },
        )
        assert cfg.orphan_ssh_endpoints() == ["orphan"]

    def test_no_volumes_all_orphan(self) -> None:
        cfg = _minimal_config(
            ssh_endpoints={
                SshEndpointSlug("a"): SshEndpoint(slug="a", host="h1"),
                SshEndpointSlug("b"): SshEndpoint(slug="b", host="h2"),
            },
        )
        assert cfg.orphan_ssh_endpoints() == ["a", "b"]

    def test_none_when_config_empty(self) -> None:
        cfg = _minimal_config()
        assert cfg.orphan_ssh_endpoints() == []


class TestOrphanVolumes:
    def test_all_used(self) -> None:
        cfg = _minimal_config(
            volumes={VolumeSlug("v"): LocalVolume(slug="v", path="/a")},
            sync_endpoints={
                SyncEndpointSlug("ep"): SyncEndpoint(slug="ep", volume="v"),
            },
        )
        assert cfg.orphan_volumes() == []

    def test_orphan_detected(self) -> None:
        cfg = _minimal_config(
            volumes={
                VolumeSlug("used"): LocalVolume(slug="used", path="/a"),
                VolumeSlug("orphan"): LocalVolume(slug="orphan", path="/b"),
            },
            sync_endpoints={
                SyncEndpointSlug("ep"): SyncEndpoint(slug="ep", volume="used"),
            },
        )
        assert cfg.orphan_volumes() == ["orphan"]

    def test_none_when_config_empty(self) -> None:
        cfg = _minimal_config()
        assert cfg.orphan_volumes() == []


class TestOrphanSyncEndpoints:
    def test_all_used(self) -> None:
        cfg = _minimal_config(
            volumes={
                VolumeSlug("v1"): LocalVolume(slug="v1", path="/a"),
                VolumeSlug("v2"): LocalVolume(slug="v2", path="/b"),
            },
            sync_endpoints={
                SyncEndpointSlug("src"): SyncEndpoint(slug="src", volume="v1"),
                SyncEndpointSlug("dst"): SyncEndpoint(slug="dst", volume="v2"),
            },
            syncs={
                SyncSlug("s"): RsyncSyncConfig(
                    slug="s",
                    source="src",
                    destination="dst",
                ),
            },
        )
        assert cfg.orphan_sync_endpoints() == []

    def test_orphan_detected(self) -> None:
        cfg = _minimal_config(
            volumes={
                VolumeSlug("v1"): LocalVolume(slug="v1", path="/a"),
                VolumeSlug("v2"): LocalVolume(slug="v2", path="/b"),
                VolumeSlug("v3"): LocalVolume(slug="v3", path="/c"),
            },
            sync_endpoints={
                SyncEndpointSlug("src"): SyncEndpoint(slug="src", volume="v1"),
                SyncEndpointSlug("dst"): SyncEndpoint(slug="dst", volume="v2"),
                SyncEndpointSlug("orphan"): SyncEndpoint(slug="orphan", volume="v3"),
            },
            syncs={
                SyncSlug("s"): RsyncSyncConfig(
                    slug="s",
                    source="src",
                    destination="dst",
                ),
            },
        )
        assert cfg.orphan_sync_endpoints() == ["orphan"]

    def test_none_when_config_empty(self) -> None:
        cfg = _minimal_config()
        assert cfg.orphan_sync_endpoints() == []
