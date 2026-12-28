"""Tests for endpoint selection in nbkp.remote.resolution."""

from nbkp.config import (
    Config,
    RemoteVolume,
    SshEndpoint,
    VolumeSlug,
)
from nbkp.remote.endpoints import EndpointFilter
from nbkp.remote.resolution import (
    resolve_all_endpoints,
    resolve_endpoint_for_volume,
)


def _remote_volume(config: Config) -> RemoteVolume:
    volume = config.volumes[VolumeSlug("remote")]
    assert isinstance(volume, RemoteVolume)
    return volume


class TestResolveEndpoint:
    def test_location_filter_with_locations(
        self,
    ) -> None:
        config = Config(
            ssh_endpoints={
                "home-server": SshEndpoint(
                    slug="home-server",
                    host="192.168.1.10",
                    location="home",
                ),
                "multi-server": SshEndpoint(
                    slug="multi-server",
                    host="10.0.0.5",
                    locations=["home", "travel"],
                ),
                "office-server": SshEndpoint(
                    slug="office-server",
                    host="10.1.0.5",
                    location="office",
                ),
            },
            volumes={
                "remote": RemoteVolume(
                    slug="remote",
                    ssh_endpoint="home-server",
                    ssh_endpoints=[
                        "home-server",
                        "multi-server",
                        "office-server",
                    ],
                    path="/data",
                ),
            },
            syncs={},
        )
        ef = EndpointFilter(locations=["travel"])
        result = resolve_endpoint_for_volume(
            config,
            _remote_volume(config),
            ef,
        )
        assert result.slug == "multi-server"

    def test_exclude_location(
        self,
    ) -> None:
        config = Config(
            ssh_endpoints={
                "home-server": SshEndpoint(
                    slug="home-server",
                    host="192.168.1.10",
                    location="home",
                ),
                "travel-server": SshEndpoint(
                    slug="travel-server",
                    host="10.0.0.5",
                    location="travel",
                ),
                "office-server": SshEndpoint(
                    slug="office-server",
                    host="10.1.0.5",
                    location="office",
                ),
            },
            volumes={
                "remote": RemoteVolume(
                    slug="remote",
                    ssh_endpoint="home-server",
                    ssh_endpoints=[
                        "home-server",
                        "travel-server",
                        "office-server",
                    ],
                    path="/data",
                ),
            },
            syncs={},
        )
        ef = EndpointFilter(exclude_locations=["home"])
        result = resolve_endpoint_for_volume(
            config,
            _remote_volume(config),
            ef,
        )
        assert result.slug == "travel-server"

    def test_exclude_and_include_location(
        self,
    ) -> None:
        config = Config(
            ssh_endpoints={
                "home-server": SshEndpoint(
                    slug="home-server",
                    host="192.168.1.10",
                    location="home",
                ),
                "travel-server": SshEndpoint(
                    slug="travel-server",
                    host="10.0.0.5",
                    location="travel",
                ),
                "office-server": SshEndpoint(
                    slug="office-server",
                    host="10.1.0.5",
                    location="office",
                ),
            },
            volumes={
                "remote": RemoteVolume(
                    slug="remote",
                    ssh_endpoint="home-server",
                    ssh_endpoints=[
                        "home-server",
                        "travel-server",
                        "office-server",
                    ],
                    path="/data",
                ),
            },
            syncs={},
        )
        ef = EndpointFilter(
            locations=["office"],
            exclude_locations=["home"],
        )
        result = resolve_endpoint_for_volume(
            config,
            _remote_volume(config),
            ef,
        )
        assert result.slug == "office-server"

    def test_exclude_all_falls_back(
        self,
    ) -> None:
        config = Config(
            ssh_endpoints={
                "home-server": SshEndpoint(
                    slug="home-server",
                    host="192.168.1.10",
                    location="home",
                ),
            },
            volumes={
                "remote": RemoteVolume(
                    slug="remote",
                    ssh_endpoint="home-server",
                    ssh_endpoints=["home-server"],
                    path="/data",
                ),
            },
            syncs={},
        )
        # Excluding all candidates falls back (keeps original list)
        ef = EndpointFilter(exclude_locations=["home"])
        result = resolve_endpoint_for_volume(
            config,
            _remote_volume(config),
            ef,
        )
        assert result.slug == "home-server"

    def test_resolve_all_endpoints_skips_excluded_volumes(
        self,
    ) -> None:
        config = Config(
            ssh_endpoints={
                "home-server": SshEndpoint(
                    slug="home-server",
                    host="192.168.1.10",
                    location="home",
                ),
                "travel-server": SshEndpoint(
                    slug="travel-server",
                    host="10.0.0.5",
                    location="travel",
                ),
            },
            volumes={
                "home-vol": RemoteVolume(
                    slug="home-vol",
                    ssh_endpoint="home-server",
                    path="/data",
                ),
                "travel-vol": RemoteVolume(
                    slug="travel-vol",
                    ssh_endpoint="travel-server",
                    path="/backup",
                ),
            },
            syncs={},
        )
        ef = EndpointFilter(exclude_locations=["home"])
        result = resolve_all_endpoints(config, ef)
        assert "home-vol" not in result
        assert "travel-vol" in result
