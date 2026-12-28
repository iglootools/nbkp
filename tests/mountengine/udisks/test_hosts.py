"""Tests for which hosts of a config run Linux, and what each allows whom."""

from nbkp.config import (
    Config,
    LocalVolume,
    LuksEncryptionConfig,
    RemoteVolume,
    SshEndpoint,
    UdisksMountConfig,
)
from nbkp.mountengine.udisks.auth import UdisksFeature
from nbkp.mountengine.udisks.hosts import LinuxHost, linux_hosts, volumes_on

_DRIVE = UdisksMountConfig(device_uuid="5941f273-f73c-44c5-a3ef-fae7248db1b6")
_IMAGE = _DRIVE.model_copy(update={"image": "/srv/docs.img"})
_LVM = UdisksMountConfig(
    device_uuid="6941f273-f73c-44c5-a3ef-fae7248db1b6",
    encryption=LuksEncryptionConfig(passphrase_id="docs"),
    logical_volume="backups/docs",
)


def _endpoint(slug: str, host: str, **fields: object) -> SshEndpoint:
    return SshEndpoint.model_validate({"slug": slug, "host": host, **fields})


def _remote(slug: str, mount: UdisksMountConfig, *endpoints: str) -> RemoteVolume:
    return RemoteVolume(
        slug=slug,
        ssh_endpoint=endpoints[0],
        ssh_endpoints=list(endpoints) if len(endpoints) > 1 else None,
        mount=mount,
    )


def _hosts(
    *volumes: LocalVolume | RemoteVolume,
    endpoints: tuple[SshEndpoint, ...] = (),
    local_is_linux: bool = True,
) -> list[LinuxHost]:
    config = Config(
        ssh_endpoints={ep.slug: ep for ep in endpoints},
        volumes={v.slug: v for v in volumes},
    )
    return linux_hosts(
        config,
        config.ssh_endpoints,
        "alice",
        local_is_linux=local_is_linux,
    )


def test_only_the_machine_that_runs_nbkp_can_be_a_mac() -> None:
    hosts = {
        local_is_linux: _hosts(
            LocalVolume(slug="plain", path="/mnt/plain"),
            RemoteVolume(slug="data", ssh_endpoint="nas", path="/srv"),
            endpoints=(_endpoint("nas", "nas.lan"),),
            local_is_linux=local_is_linux,
        )
        for local_is_linux in (True, False)
    }

    assert [h.name for h in hosts[True]] == ["localhost", "nas"]
    assert [h.name for h in hosts[False]] == ["nas"]
    assert not any(h.uses_udisks for h in hosts[True])


def test_a_drive_of_udisks_says_that_this_machine_runs_linux() -> None:
    [host] = _hosts(LocalVolume(slug="usb", mount=_DRIVE), local_is_linux=False)
    assert host.uses_udisks


def test_each_host_allows_only_what_its_volumes_need() -> None:
    """Regression: LVM on one host made the rule of every host allow managing it."""
    pi, nas = _endpoint("pi", "pi.lan", user="pi"), _endpoint("nas", "nas.lan")

    hosts = _hosts(
        LocalVolume(slug="usb", mount=_DRIVE),
        _remote("lvm", _LVM, "pi"),
        _remote("image", _IMAGE, "nas"),
        endpoints=(pi, nas),
    )

    assert [(h.name, h.grants) for h in hosts] == [
        ("localhost", {"alice": frozenset()}),
        ("pi", {"pi": {UdisksFeature.ENCRYPTION, UdisksFeature.LVM}}),
        ("nas", {"alice": {UdisksFeature.DISK_IMAGE}}),
    ]


def test_the_endpoints_of_one_volume_are_one_host() -> None:
    lan = _endpoint("lan", "10.0.0.2", user="pi")
    wan = _endpoint("wan", "home.example.org", user="pi")

    [host] = _hosts(
        _remote("a", _DRIVE, "lan"),
        _remote("b", _IMAGE, "wan"),
        _remote("c", _LVM, "lan", "wan"),
        endpoints=(lan, wan),
    )

    assert host.names == ("lan", "wan")
    assert host.grants == {
        "pi": {UdisksFeature.DISK_IMAGE, UdisksFeature.ENCRYPTION, UdisksFeature.LVM},
    }


def test_endpoints_with_one_address_are_one_host_with_two_users() -> None:
    """The host has one rules file, so it must authorize both."""
    [host] = _hosts(
        _remote("a", _DRIVE, "one"),
        _remote("b", _IMAGE, "two"),
        endpoints=(
            _endpoint("one", "nas.lan", user="ann"),
            _endpoint("two", "nas.lan", user="bob"),
        ),
    )

    assert host.names == ("one", "two")
    assert host.grants == {"ann": frozenset(), "bob": {UdisksFeature.DISK_IMAGE}}


def test_one_address_is_another_host_on_another_port_or_behind_a_bastion() -> None:
    hosts = _hosts(
        _remote("a", _DRIVE, "one"),
        _remote("b", _DRIVE, "two"),
        _remote("c", _DRIVE, "three"),
        endpoints=(
            _endpoint("one", "10.0.0.2"),
            _endpoint("two", "10.0.0.2", port=2222),
            _endpoint("three", "10.0.0.2", **{"proxy-jump": "bastion"}),
            _endpoint("bastion", "bastion.example.org"),
        ),
    )

    assert [h.name for h in hosts] == ["one", "two", "three"]


def test_a_host_has_the_volumes_that_udisks_does_not_mount_too() -> None:
    lan, wan, other = (_endpoint(slug, slug) for slug in ("lan", "wan", "other"))
    volumes = [
        LocalVolume(slug="here", path="/mnt/here"),
        LocalVolume(slug="drive", mount=_DRIVE),
        _remote("a", _DRIVE, "lan", "wan"),
        RemoteVolume(slug="plain", ssh_endpoint="wan", path="/srv"),
        RemoteVolume(slug="elsewhere", ssh_endpoint="other", path="/srv"),
    ]
    config = Config(
        ssh_endpoints={ep.slug: ep for ep in (lan, wan, other)},
        volumes={v.slug: v for v in volumes},
    )

    [local, remote, elsewhere] = linux_hosts(
        config,
        config.ssh_endpoints,
        "alice",
        local_is_linux=True,
    )

    assert volumes_on(local, config) == ["here", "drive"]
    assert volumes_on(remote, config) == ["a", "plain"]
    assert volumes_on(elsewhere, config) == ["elsewhere"]


def test_a_given_user_replaces_all_those_of_the_host() -> None:
    [host] = _hosts(
        _remote("a", _LVM, "one"),
        _remote("b", _IMAGE, "two"),
        endpoints=(
            _endpoint("one", "nas.lan", user="ann"),
            _endpoint("two", "nas.lan", user="bob"),
        ),
    )
    assert host.with_user("backup").grants == {
        "backup": {
            UdisksFeature.DISK_IMAGE,
            UdisksFeature.ENCRYPTION,
            UdisksFeature.LVM,
        },
    }
