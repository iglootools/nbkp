from pathlib import Path
from typing import cast

import paramiko
import pytest

from nbkp.config import (
    Config,
    LocalVolume,
    RemoteVolume,
    SshConnectionOptions,
    SshEndpoint,
    SshEndpointSlug,
    VolumeSlug,
)
from nbkp.remote.endpoints import EndpointFilter, NetworkType
from nbkp.remote.resolution import (
    AddressLookupFn,
    SshConfigError,
    SshConfigErrorKind,
    dns_lookup,
    enrich_from_ssh_config,
    is_private_host,
    load_ssh_config,
    resolve_all_endpoints,
    resolve_host,
    resolve_hostname,
    resolve_proxy_chain,
)

_NO_SSH_CONFIG = paramiko.SSHConfig()


def _ssh_config(text: str) -> paramiko.SSHConfig:
    # paramiko leaves from_text unannotated; retire the cast when it annotates it.
    return cast("paramiko.SSHConfig", paramiko.SSHConfig.from_text(text))


def _fixed_lookup(table: dict[str, set[str]]) -> AddressLookupFn:
    """Return an address lookup answering from ``table`` (unknown hosts: None)."""
    return table.get


def _unresolvable(_host: str) -> set[str] | None:
    return None


class TestLoadSshConfig:
    def test_missing_file_is_empty_config(self, tmp_path: Path) -> None:
        cfg = load_ssh_config(tmp_path / "absent")
        assert cfg.lookup("mynas") == {"hostname": "mynas"}

    def test_reads_file(self, tmp_path: Path) -> None:
        path = tmp_path / "config"
        path.write_text("Host mynas\n  HostName 192.168.1.100\n")
        assert load_ssh_config(path).lookup("mynas")["hostname"] == "192.168.1.100"


class TestResolveHostname:
    """Tests for resolve_hostname (SSH config lookup)."""

    def test_from_ssh_config(self) -> None:
        cfg = _ssh_config("Host mynas\n  HostName 192.168.1.100\n")
        assert resolve_hostname("mynas", cfg) == "192.168.1.100"

    def test_no_ssh_config(self) -> None:
        assert resolve_hostname("mynas", _NO_SSH_CONFIG) == "mynas"

    def test_not_in_config(self) -> None:
        cfg = _ssh_config("Host other\n  HostName 10.0.0.1\n")
        assert resolve_hostname("mynas", cfg) == "mynas"

    def test_with_port_and_user(self) -> None:
        cfg = _ssh_config(
            "Host mynas\n  HostName 192.168.1.100\n  Port 2222\n  User backup\n",
        )
        # resolve_hostname only returns the hostname
        assert resolve_hostname("mynas", cfg) == "192.168.1.100"


class TestResolveHost:
    """Tests for resolve_host (SSH config + DNS)."""

    def test_via_ssh_config(self) -> None:
        cfg = _ssh_config("Host mynas\n  HostName 192.168.1.100\n")
        lookup = _fixed_lookup({"192.168.1.100": {"192.168.1.100"}})
        assert resolve_host("mynas", cfg, lookup) == {"192.168.1.100"}

    def test_none_when_host_unresolvable(self) -> None:
        assert (
            resolve_host("nonexistent.invalid", _NO_SSH_CONFIG, _unresolvable) is None
        )

    def test_dns_lookup_localhost(self) -> None:
        addrs = dns_lookup("localhost")
        assert addrs is not None
        assert len(addrs) > 0

    @pytest.mark.parametrize("hostname", ["nas..lan", f"{'a' * 64}.lan"])
    def test_dns_lookup_malformed_name_is_unresolvable(self, hostname: str) -> None:
        """Regression: the IDNA UnicodeError escaped as a traceback."""
        assert dns_lookup(hostname) is None


class TestIsPrivateHost:
    """Tests for is_private_host (SSH config + DNS + IP)."""

    def test_private_via_ssh_config(self) -> None:
        cfg = _ssh_config("Host mynas\n  HostName 192.168.1.100\n")
        lookup = _fixed_lookup({"192.168.1.100": {"192.168.1.100"}})
        assert is_private_host("mynas", cfg, lookup) is True

    def test_public_via_ssh_config(self) -> None:
        cfg = _ssh_config("Host mypublic\n  HostName 8.8.8.8\n")
        lookup = _fixed_lookup({"8.8.8.8": {"8.8.8.8"}})
        assert is_private_host("mypublic", cfg, lookup) is False

    def test_mixed_addresses_are_public(self) -> None:
        lookup = _fixed_lookup({"dual": {"192.168.1.1", "8.8.8.8"}})
        assert is_private_host("dual", _NO_SSH_CONFIG, lookup) is False

    def test_unknown_when_host_unresolvable(self) -> None:
        assert (
            is_private_host("nonexistent.invalid", _NO_SSH_CONFIG, _unresolvable)
            is None
        )

    def test_private_when_host_is_localhost(self) -> None:
        lookup = _fixed_lookup({"localhost": {"127.0.0.1", "::1"}})
        assert is_private_host("localhost", _NO_SSH_CONFIG, lookup) is True


_NAS_SSH_CONFIG = _ssh_config(
    "Host mynas\n"
    "  HostName 192.168.1.100\n"
    "  Port 5022\n"
    "  User backup\n"
    "  IdentityFile ~/.ssh/nas_key\n",
)


class TestEnrichFromSshConfig:
    def test_fills_port_from_ssh_config(self) -> None:
        ep = SshEndpoint(slug="nas", host="mynas")
        assert enrich_from_ssh_config(ep, _NAS_SSH_CONFIG).port == 5022

    def test_fills_user_from_ssh_config(self) -> None:
        ep = SshEndpoint(slug="nas", host="mynas")
        assert enrich_from_ssh_config(ep, _NAS_SSH_CONFIG).user == "backup"

    def test_fills_key_from_ssh_config(self) -> None:
        ep = SshEndpoint(slug="nas", host="mynas")
        enriched = enrich_from_ssh_config(ep, _NAS_SSH_CONFIG)
        assert enriched.key is not None
        assert enriched.key.endswith("nas_key")
        assert "~" not in enriched.key

    def test_explicit_port_takes_precedence(self) -> None:
        ep = SshEndpoint(slug="nas", host="mynas", port=2222)
        assert enrich_from_ssh_config(ep, _NAS_SSH_CONFIG).port == 2222

    def test_explicit_user_takes_precedence(self) -> None:
        ep = SshEndpoint(slug="nas", host="mynas", user="admin")
        assert enrich_from_ssh_config(ep, _NAS_SSH_CONFIG).user == "admin"

    def test_explicit_key_takes_precedence(self) -> None:
        ep = SshEndpoint(slug="nas", host="mynas", key="/my/key")
        assert enrich_from_ssh_config(ep, _NAS_SSH_CONFIG).key == "/my/key"

    def test_non_numeric_port_is_an_ssh_config_error(self) -> None:
        ep = SshEndpoint(slug="nas", host="mynas")
        ssh_config = _ssh_config("Host mynas\n  Port ssh\n")

        with pytest.raises(SshConfigError) as excinfo:
            enrich_from_ssh_config(ep, ssh_config)
        assert (excinfo.value.kind, excinfo.value.host, excinfo.value.value) == (
            SshConfigErrorKind.INVALID_PORT,
            "mynas",
            "ssh",
        )

    def test_non_numeric_port_is_ignored_when_port_is_explicit(self) -> None:
        ep = SshEndpoint(slug="nas", host="mynas", port=2222)
        ssh_config = _ssh_config("Host mynas\n  Port ssh\n")
        assert enrich_from_ssh_config(ep, ssh_config).port == 2222

    def test_no_ssh_config_returns_unchanged(self) -> None:
        ep = SshEndpoint(slug="nas", host="mynas")
        assert enrich_from_ssh_config(ep, _NO_SSH_CONFIG) == ep

    def test_host_not_in_ssh_config(self) -> None:
        ep = SshEndpoint(slug="other", host="unknown")
        assert enrich_from_ssh_config(ep, _NAS_SSH_CONFIG) == ep

    def test_host_preserved_as_alias(self) -> None:
        ep = SshEndpoint(slug="nas", host="mynas")
        assert enrich_from_ssh_config(ep, _NAS_SSH_CONFIG).host == "mynas"

    def test_unrelated_fields_preserved(self) -> None:
        ep = SshEndpoint(
            slug="nas",
            host="mynas",
            proxy_jump="bastion",
            connection_options=SshConnectionOptions(
                forward_agent=True,
            ),
        )
        enriched = enrich_from_ssh_config(ep, _NAS_SSH_CONFIG)
        assert enriched.proxy_jump == "bastion"
        assert enriched.connection_options.forward_agent is True
        # SSH config fields still filled
        assert enriched.port == 5022
        assert enriched.user == "backup"

    def test_fills_all_fields_at_once(self) -> None:
        ep = SshEndpoint(slug="nas", host="mynas")
        enriched = enrich_from_ssh_config(ep, _NAS_SSH_CONFIG)
        assert enriched.port == 5022
        assert enriched.user == "backup"
        assert enriched.key is not None
        assert enriched.key.endswith("nas_key")


class TestResolveAllEndpoints:
    def _config(self) -> Config:
        return Config(
            ssh_endpoints={
                "nas-lan": SshEndpoint(slug="nas-lan", host="mynas"),
                "nas-wan": SshEndpoint(slug="nas-wan", host="nas.example.com"),
            },
            volumes={
                "local": LocalVolume(slug="local", path="/data"),
                "nas": RemoteVolume(
                    slug="nas",
                    ssh_endpoint="nas-lan",
                    ssh_endpoints=["nas-lan", "nas-wan"],
                    path="/backups",
                ),
            },
        )

    def test_enriches_with_given_ssh_config(self) -> None:
        resolved = resolve_all_endpoints(
            self._config(),
            ssh_config=_NAS_SSH_CONFIG,
            lookup=_fixed_lookup({"192.168.1.100": {"192.168.1.100"}}),
        )
        assert set(resolved) == {"nas"}
        assert resolved[VolumeSlug("nas")].server.port == 5022

    def test_network_filter_uses_given_lookup(self) -> None:
        lookup = _fixed_lookup(
            {"192.168.1.100": {"192.168.1.100"}, "nas.example.com": {"8.8.8.8"}},
        )
        resolved = resolve_all_endpoints(
            self._config(),
            EndpointFilter(network=NetworkType.PUBLIC),
            ssh_config=_NAS_SSH_CONFIG,
            lookup=lookup,
        )
        assert resolved[VolumeSlug("nas")].server.slug == "nas-wan"

    def test_unresolvable_first_candidate_skipped_without_filter(self) -> None:
        """On the road, ``mynas`` does not resolve: ``nas-wan`` is used."""
        resolved = resolve_all_endpoints(
            self._config(),
            ssh_config=_NO_SSH_CONFIG,
            lookup=_fixed_lookup({"nas.example.com": {"8.8.8.8"}}),
        )
        assert resolved[VolumeSlug("nas")].server.slug == "nas-wan"

    def test_unresolvable_first_candidate_skipped_with_filter(self) -> None:
        resolved = resolve_all_endpoints(
            self._config(),
            EndpointFilter(exclude_locations=["office"]),
            ssh_config=_NO_SSH_CONFIG,
            lookup=_fixed_lookup({"nas.example.com": {"8.8.8.8"}}),
        )
        assert resolved[VolumeSlug("nas")].server.slug == "nas-wan"

    def test_first_resolvable_candidate_kept(self) -> None:
        resolved = resolve_all_endpoints(
            self._config(),
            ssh_config=_NO_SSH_CONFIG,
            lookup=_fixed_lookup(
                {"mynas": {"192.168.1.100"}, "nas.example.com": {"8.8.8.8"}},
            ),
        )
        assert resolved[VolumeSlug("nas")].server.slug == "nas-lan"

    def test_no_candidate_resolves_falls_back_to_first(self) -> None:
        resolved = resolve_all_endpoints(
            self._config(),
            ssh_config=_NO_SSH_CONFIG,
            lookup=_unresolvable,
        )
        assert resolved[VolumeSlug("nas")].server.slug == "nas-lan"

    def test_single_candidate_not_looked_up(self) -> None:
        looked_up: list[str] = []

        def lookup(host: str) -> set[str] | None:
            looked_up.append(host)
            return None

        config = Config(
            ssh_endpoints={"nas-lan": SshEndpoint(slug="nas-lan", host="mynas")},
            volumes={
                "nas": RemoteVolume(slug="nas", ssh_endpoint="nas-lan", path="/b"),
            },
        )
        resolved = resolve_all_endpoints(
            config,
            ssh_config=_NO_SSH_CONFIG,
            lookup=lookup,
        )
        assert resolved[VolumeSlug("nas")].server.slug == "nas-lan"
        assert looked_up == []

    def test_resolves_each_hostname_once(self) -> None:
        config = Config(
            ssh_endpoints={
                "nas-lan": SshEndpoint(slug="nas-lan", host="nas.lan"),
                "nas-wan": SshEndpoint(slug="nas-wan", host="nas.example.com"),
            },
            volumes={
                slug: RemoteVolume(
                    slug=slug,
                    ssh_endpoint="nas-lan",
                    ssh_endpoints=["nas-lan", "nas-wan"],
                    path=f"/{slug}",
                )
                for slug in ("drive-a", "drive-b")
            },
        )
        table = {"nas.lan": {"192.168.1.100"}, "nas.example.com": {"8.8.8.8"}}
        queried: list[str] = []

        def lookup(host: str) -> set[str] | None:
            queried.append(host)
            return table.get(host)

        resolved = resolve_all_endpoints(
            config,
            EndpointFilter(network=NetworkType.PRIVATE),
            ssh_config=_NO_SSH_CONFIG,
            lookup=lookup,
        )
        assert {r.server.slug for r in resolved.values()} == {"nas-lan"}
        assert sorted(queried) == ["nas.example.com", "nas.lan"]


def _nested_proxy_config() -> Config:
    """``target`` jumps through ``b1``, which is reachable only through ``b2``."""
    return Config(
        ssh_endpoints={
            "b2": SshEndpoint(slug="b2", host="b2.example.com"),
            "b1": SshEndpoint(slug="b1", host="b1.internal", proxy_jump="b2"),
            "target": SshEndpoint(
                slug="target",
                host="target.internal",
                proxy_jump="b1",
            ),
        },
        volumes={
            "nas": RemoteVolume(slug="nas", ssh_endpoint="target", path="/backups"),
        },
    )


class TestResolveProxyChain:
    def test_no_proxy(self) -> None:
        config = Config(ssh_endpoints={"s": SshEndpoint(slug="s", host="s.lan")})
        assert (
            resolve_proxy_chain(config, config.ssh_endpoints[SshEndpointSlug("s")])
            == []
        )

    def test_bastion_chain_comes_before_bastion(self) -> None:
        config = _nested_proxy_config()
        chain = resolve_proxy_chain(
            config,
            config.ssh_endpoints[SshEndpointSlug("target")],
        )
        assert [ep.slug for ep in chain] == ["b2", "b1"]

    def test_expands_every_level(self) -> None:
        config = Config(
            ssh_endpoints={
                "b3": SshEndpoint(slug="b3", host="b3.example.com"),
                "b2": SshEndpoint(slug="b2", host="b2.internal", proxy_jump="b3"),
                "b1": SshEndpoint(slug="b1", host="b1.internal", proxy_jump="b2"),
                "target": SshEndpoint(slug="target", host="t", proxy_jump="b1"),
            },
        )
        chain = resolve_proxy_chain(
            config,
            config.ssh_endpoints[SshEndpointSlug("target")],
        )
        assert [ep.slug for ep in chain] == ["b3", "b2", "b1"]

    def test_shared_bastion_jumped_through_once(self) -> None:
        """``proxy-jumps: [b1, b2]`` where ``b1`` jumps through ``b2``."""
        config = Config(
            ssh_endpoints={
                "b2": SshEndpoint(slug="b2", host="b2.example.com"),
                "b1": SshEndpoint(slug="b1", host="b1.internal", proxy_jump="b2"),
                "target": SshEndpoint(
                    slug="target",
                    host="t",
                    proxy_jumps=["b1", "b2"],
                ),
            },
        )
        chain = resolve_proxy_chain(
            config,
            config.ssh_endpoints[SshEndpointSlug("target")],
        )
        assert [ep.slug for ep in chain] == ["b2", "b1"]

    def test_resolved_endpoint_carries_nested_hops(self) -> None:
        resolved = resolve_all_endpoints(
            _nested_proxy_config(),
            ssh_config=_NO_SSH_CONFIG,
            lookup=_unresolvable,
        )
        assert [ep.slug for ep in resolved[VolumeSlug("nas")].proxy_chain] == [
            "b2",
            "b1",
        ]
