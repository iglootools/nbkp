"""
The Linux hosts of the config, and what udisks has to allow on each.

Several SSH endpoints can lead to one host, such as one for home and one for away.
A host has a single polkit rules file, so they are put together here.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from functools import reduce

from nbkp.config import (
    LOCAL_HOST_SLUG,
    Config,
    DriveConfig,
    RemoteVolume,
    SshEndpoint,
    SshEndpointSlug,
    UdisksMountConfig,
    VeraCryptEncryptionConfig,
    Volume,
    VolumeSlug,
)
from nbkp.mountengine.udisks.auth import (
    POLKIT_RULES_PATH,
    AuthRuleBlock,
    UdisksFeature,
    features_of,
    generate_polkit_rules,
    opened_ids,
)


@dataclass(frozen=True)
class LinuxHost:
    """A Linux host with volumes, whether udisks mounts any of them or not."""

    endpoints: tuple[SshEndpointSlug, ...]
    """The SSH endpoints that lead to it, none for the machine nbkp runs on."""
    reached_by: Volume
    """One of its volumes, to run commands on the host with."""
    grants: Mapping[str, frozenset[UdisksFeature]]
    """The users nbkp is there, each with the features its volumes use. None when udisks
    mounts nothing there."""
    volumes: Mapping[UdisksFeature, tuple[VolumeSlug, ...]]
    """The volumes that use each feature."""
    opened: frozenset[str] = frozenset()
    """The :func:`~nbkp.mountengine.udisks.auth.opened_ids` of the volumes."""
    uses_veracrypt: bool = False
    uses_btrfs: bool = False
    """Whether a volume keeps btrfs snapshots, or its drive is described as btrfs."""
    discovers_btrfs: bool = False
    """Whether one of those has no fixed path, so that no fstab entry can give it its
    mount options."""

    @property
    def uses_udisks(self) -> bool:
        """Whether udisks mounts any of its volumes."""
        return bool(self.grants)

    @property
    def names(self) -> tuple[SshEndpointSlug, ...]:
        """All the names the host goes by, the main one first."""
        return self.endpoints or (LOCAL_HOST_SLUG,)

    @property
    def name(self) -> SshEndpointSlug:
        """Its main name: the slug of an endpoint, or ``localhost``."""
        return self.names[0]

    def with_user(self, user: str) -> LinuxHost:
        """Return this host with *user* in the place of all its users."""
        return replace(
            self,
            grants=_grants((user, features) for features in self.grants.values()),
        )

    def polkit_block(self) -> AuthRuleBlock:
        """Return the polkit rules file to install there."""
        return AuthRuleBlock(
            "polkit rules",
            POLKIT_RULES_PATH,
            generate_polkit_rules(self.grants, self.opened),
        )


def linux_hosts(
    config: Config,
    endpoints: Mapping[SshEndpointSlug, SshEndpoint],
    local_user: str,
    *,
    local_is_linux: bool,
) -> list[LinuxHost]:
    """
    Return the Linux hosts that have volumes, in the order of the config.

    Every remote one is taken for Linux: preflight fails for any other.
    *local_is_linux* says it for the machine nbkp runs on, which also is when udisks
    mounts a volume there.

    *endpoints* are those of the config, as ssh connects to them
    (:func:`~nbkp.remote.resolution.dialed_endpoints`).

    The user is that of the SSH endpoint, or *local_user* for a local volume and for
    an endpoint without one.
    """
    groups = reduce(
        _add_to_groups,
        (_same_host(endpoints, _slugs(volume)) for volume in config.volumes.values()),
        list[tuple[SshEndpointSlug, ...]](),
    )

    btrfs = {
        endpoint.volume
        for endpoint in config.sync_endpoints.values()
        if endpoint.snapshot_mode == "btrfs"
    }

    def volumes_of(group: tuple[SshEndpointSlug, ...]) -> list[Volume]:
        # The endpoints of a volume all lead to one host. A local one has none.
        return [
            volume
            for volume in config.volumes.values()
            if set(_slugs(volume)) <= set(group) and bool(_slugs(volume)) == bool(group)
        ]

    def is_linux(host: LinuxHost) -> bool:
        return bool(host.endpoints) or host.uses_udisks or local_is_linux

    def host(group: tuple[SshEndpointSlug, ...]) -> LinuxHost:
        volumes = volumes_of(group)
        there = [
            (volume, features)
            for volume in volumes
            if (features := features_of(volume)) is not None
        ]
        return LinuxHost(
            endpoints=group,
            reached_by=volumes[0],
            grants=_grants(
                (_user_of(endpoints, slug) or local_user, features)
                for volume, features in there
                for slug in _candidates(volume)
            ),
            volumes={
                feature: tuple(v.slug for v, features in there if feature in features)
                for feature in UdisksFeature
            },
            opened=frozenset(i for volume, _ in there for i in opened_ids(volume)),
            uses_veracrypt=any(_is_veracrypt(volume) for volume, _ in there),
            uses_btrfs=any(
                volume.slug in btrfs or _is_btrfs(volume) for volume, _ in there
            ),
            discovers_btrfs=any(
                volume.slug in btrfs and volume.path is None for volume, _ in there
            ),
        )

    return [h for h in map(host, groups) if is_linux(h)]


def _is_btrfs(volume: Volume) -> bool:
    match volume.mount:
        case UdisksMountConfig(drive=DriveConfig(filesystem="btrfs")):
            return True
        case _:
            return False


def volumes_on(host: LinuxHost, config: Config) -> list[VolumeSlug]:
    """Return every volume on *host*, those that udisks does not mount included."""
    return [
        volume.slug
        for volume in config.volumes.values()
        # The endpoints of a volume all lead to one host. A local one has none.
        if set(_slugs(volume)) & set(host.endpoints)
        or not (_slugs(volume) or host.endpoints)
    ]


def _is_veracrypt(volume: Volume) -> bool:
    match volume.mount:
        case UdisksMountConfig(encryption=VeraCryptEncryptionConfig()):
            return True
        case _:
            return False


def _candidates(volume: Volume) -> list[SshEndpointSlug | None]:
    """Return the endpoints nbkp may use for *volume*, ``None`` for a local one."""
    match volume:
        case RemoteVolume():
            return [*volume.endpoint_candidates]
        case _:
            return [None]


def _slugs(volume: Volume) -> list[SshEndpointSlug]:
    """Return every endpoint *volume* names, none for a local one."""
    match volume:
        case RemoteVolume():
            named = [volume.ssh_endpoint, *volume.endpoint_candidates]
            return list(dict.fromkeys(named))
        case _:
            return []


def _user_of(
    endpoints: Mapping[SshEndpointSlug, SshEndpoint],
    slug: SshEndpointSlug | None,
) -> str | None:
    return endpoints[slug].user if slug is not None else None


def _same_host(
    endpoints: Mapping[SshEndpointSlug, SshEndpoint],
    slugs: list[SshEndpointSlug],
) -> tuple[SshEndpointSlug, ...]:
    """Return *slugs*, and the other endpoints that connect to the same address."""

    def address(slug: SshEndpointSlug) -> tuple[str, int, tuple[SshEndpointSlug, ...]]:
        # An address can be another host's behind another bastion.
        ep = endpoints[slug]
        return ep.host, ep.port, tuple(ep.proxy_jump_chain)

    addresses = {address(slug) for slug in slugs}
    others = [slug for slug in endpoints if address(slug) in addresses]
    return tuple(dict.fromkeys([*slugs, *others]))


def _add_to_groups(
    groups: list[tuple[SshEndpointSlug, ...]],
    new: tuple[SshEndpointSlug, ...],
) -> list[tuple[SshEndpointSlug, ...]]:
    """Return *groups* with *new*, merged into the ones it shares an endpoint with."""
    # The local machine has no endpoint, and is only the same as itself.
    same = [g for g in groups if set(g) & set(new) or g == new]
    merged = tuple(dict.fromkeys(slug for g in [*same, new] for slug in g))
    if not same:
        return [*groups, merged]
    return [merged if g == same[0] else g for g in groups if g not in same[1:]]


def _grants(
    pairs: Iterable[tuple[str, frozenset[UdisksFeature]]],
) -> dict[str, frozenset[UdisksFeature]]:
    return reduce(
        lambda grants, pair: {
            **grants,
            pair[0]: grants.get(pair[0], frozenset()) | pair[1],
        },
        pairs,
        dict[str, frozenset[UdisksFeature]](),
    )
