"""
The root config model and the validation that spans its sections.

Cross-references (volumes to SSH endpoints, sync endpoints to volumes, syncs to
sync endpoints) and whole-config rules such as cycle detection are checked here,
once every section has been parsed.
"""

import enum
import posixpath
import re
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from graphlib import CycleError, TopologicalSorter
from itertools import combinations
from typing import Any, overload

from pydantic import Field, field_validator, model_validator

from nbkp.config.protocol.base import ConfigModel, is_raw_mapping
from nbkp.config.protocol.credentials import CredentialId
from nbkp.config.protocol.database import DatabaseSyncConfig
from nbkp.config.protocol.ends import (
    CloudFolder,
    Commands,
    EndSlug,
    GitServer,
    OnService,
    Repository,
    ServiceSource,
)
from nbkp.config.protocol.errors import (
    ConfigValidationErrorKind,
    ReferenceKind,
    config_error,
)
from nbkp.config.protocol.forge import ForgeSyncConfig
from nbkp.config.protocol.git import GitSyncConfig
from nbkp.config.protocol.image_holders import (
    holders,
    possible_holders,
    with_holders,
)
from nbkp.config.protocol.in_place_snapshots import (
    InPlaceSnapshots,
    InPlaceSnapshotSyncConfig,
    VolumeInPlaceSnapshotsConfig,
    derive_in_place_snapshots,
    in_place_snapshot_errors,
    resolve_in_place_snapshots,
)
from nbkp.config.protocol.rclone import RcloneSyncConfig
from nbkp.config.protocol.repository import REPOSITORY_DIR, RepositorySyncConfig
from nbkp.config.protocol.service import (
    BaseService,
    ForgeService,
    RcloneService,
    RepositoryService,
    SecretFallback,
    Service,
)
from nbkp.config.protocol.slugs import (
    ServiceSlug,
    SshEndpointSlug,
    SyncEndpointSlug,
    SyncEndSlug,
    SyncSlug,
    VolumeSlug,
)
from nbkp.config.protocol.ssh_endpoint import SshEndpoint
from nbkp.config.protocol.sync import (
    BaseSyncConfig,
    CommandSyncConfig,
    HostSyncConfig,
    RsyncSyncConfig,
    SyncConfig,
)
from nbkp.config.protocol.sync_base import ServiceSyncConfig
from nbkp.config.protocol.sync_endpoint import SyncEndpoint
from nbkp.config.protocol.volume import (
    RemoteVolume,
    Volume,
    endpoint_of,
    image_location,
    in_same_place,
    on_volume_of,
    resolve_endpoint_path,
)


class CredentialProvider(enum.StrEnum):
    """Where nbkp gets the secrets it uses, the passphrases of volumes among them."""

    KEYRING = enum.auto()
    PROMPT = enum.auto()
    ENV = enum.auto()
    COMMAND = enum.auto()


PASSPHRASE_ENV_PREFIX = "NBKP_PASSPHRASE_"  # noqa: S105 -- a variable name


def passphrase_env_var(passphrase_id: CredentialId) -> str:
    """
    Environment variable the ``env`` provider reads for ``passphrase_id``.

    Every character outside ``[A-Z0-9]`` becomes ``_``, so the name is one a
    POSIX shell can ``export``; distinct ids can then share a name, which
    config validation rejects.
    """
    return PASSPHRASE_ENV_PREFIX + re.sub(r"[^A-Z0-9]", "_", passphrase_id.upper())


# Key pairs where setting one half in a child endpoint must drop the other
# half inherited from its parent, so the merge does not trip the exclusivity
# validators. Keys are compared in kebab-case (see ``_kebab_keys``).
_EXCLUSIVE_KEY_GROUPS: tuple[frozenset[str], ...] = (
    frozenset({"proxy-jump", "proxy-jumps"}),
    frozenset({"location", "locations"}),
)


def _stale_exclusive_keys(child: Mapping[str, Any]) -> set[str]:
    """Inherited keys to drop because the child set the other half of a group."""
    return {
        key
        for group in _EXCLUSIVE_KEY_GROUPS
        if group & child.keys()
        for key in group - child.keys()
    }


# Nested sections a child overlays key by key rather than replacing, so that
# setting ``compress`` does not drop the parent's known-hosts file or timeouts.
_MERGED_SECTIONS = frozenset({"connection-options"})


def _kebab_keys(raw: Mapping[str, Any]) -> dict[str, Any]:
    """
    Spell every key of a raw mapping in kebab-case.

    ``ConfigModel`` accepts the Python field names (``proxy_jumps``) as well
    as the kebab-case keys, so a parent and a child may spell the same field
    differently: merging must see them as one key, or both survive and trip
    the exclusivity validators.
    """
    return {k.replace("_", "-"): v for k, v in raw.items()}


def _overlay_field(key: str, parent_value: object, child_value: object) -> object:
    return (
        {**_kebab_keys(parent_value), **_kebab_keys(child_value)}
        if key in _MERGED_SECTIONS
        and is_raw_mapping(parent_value)
        and is_raw_mapping(child_value)
        else child_value
    )


# Keys that identify the parent endpoint rather than configure it.
_NOT_INHERITED = frozenset({"extends", "slug"})


def _merge_endpoint(
    parent: Mapping[str, Any],
    child: Mapping[str, Any],
) -> dict[str, Any]:
    """
    Overlay a child endpoint's raw fields on its resolved parent's.

    The child keeps its own ``extends`` (the parent's is not inherited), so
    the merged endpoint still records which endpoint it was built from. The
    parent's ``slug`` is not inherited either: it names the parent, and the
    child takes its slug from its own key. Keys come out in kebab-case.
    """
    parent_fields = _kebab_keys(parent)
    child_fields = _kebab_keys(child)
    stale = _stale_exclusive_keys(child_fields)
    merged = {
        **{k: v for k, v in parent_fields.items() if k not in _NOT_INHERITED},
        **{
            k: _overlay_field(k, parent_fields.get(k), v)
            for k, v in child_fields.items()
        },
    }
    return {k: v for k, v in merged.items() if k not in stale}


def _resolve_endpoint(
    endpoints: Mapping[str, Any],
    slug: str,
    chain: tuple[str, ...],
) -> object:
    """
    Resolve one raw endpoint's ``extends`` chain into a flat mapping.

    ``chain`` holds the slugs visited so far, ending with ``slug``, for cycle
    detection. Non-mapping entries, and entries whose ``extends`` is not a
    string, are returned as-is for pydantic to reject.
    """
    ep = endpoints[slug]
    parent_slug = ep.get("extends") if is_raw_mapping(ep) else None
    if not isinstance(parent_slug, str):
        return ep
    elif parent_slug in chain:
        raise config_error(
            ConfigValidationErrorKind.CIRCULAR_EXTENDS,
            chain=[*chain, parent_slug],
        )
    elif parent_slug not in endpoints:
        raise _unknown_reference(ReferenceKind.EXTENDS, slug, parent_slug)
    else:
        parent = _resolve_endpoint(endpoints, parent_slug, (*chain, parent_slug))
        return _merge_endpoint(parent, ep) if is_raw_mapping(parent) else ep


def _inject_slug(slug: str, data: object) -> object:
    match data:
        case {"slug": object() as declared} if declared != slug:
            # Sync endpoints and ``--volume`` look entries up by key, endpoint
            # resolution and mount results by ``slug``: if they differed,
            # commands for one volume could reach another volume's host.
            raise config_error(
                ConfigValidationErrorKind.SLUG_MISMATCH,
                entry=slug,
                declared=repr(declared),
            )
        case _ if is_raw_mapping(data) and "slug" not in data:
            return {**data, "slug": slug}
        case _:
            return data


def _default_type(entries: object) -> object:
    """Make a sync that names no ``type`` an rsync sync: pydantic selects by it."""
    return (
        {
            slug: {"type": "rsync", **data}
            if is_raw_mapping(data) and "type" not in data
            else data
            for slug, data in entries.items()
        }
        if is_raw_mapping(entries)
        else entries
    )


def _inject_slugs(entries: object) -> object:
    return (
        {slug: _inject_slug(slug, data) for slug, data in entries.items()}
        if is_raw_mapping(entries)
        else entries
    )


def _unknown_reference(reference: ReferenceKind, referrer: str, ref: str) -> ValueError:
    """Return the error for *referrer*'s *reference* to *ref*, which does not exist."""
    return config_error(
        ConfigValidationErrorKind.UNKNOWN_REFERENCE,
        reference=reference.value,
        referrer=referrer,
        ref=ref,
    )


def _raise_first(errors: Iterable[ValueError]) -> None:
    """
    Raise the first error a lazy check yields, if any.

    Checks are generators consumed in order, so a later check (e.g. one that
    indexes ``volumes`` by a sync endpoint's volume) only runs once the
    earlier reference checks it relies on have passed.
    """
    error = next(iter(errors), None)
    if error is not None:
        raise error


def _is_nested(path_a: str, path_b: str) -> bool:
    """Whether one subdir (``""`` = volume root) contains the other."""
    norm_a = f"{path_a}/" if path_a else ""
    norm_b = f"{path_b}/" if path_b else ""
    return norm_a.startswith(norm_b) or norm_b.startswith(norm_a)


def _is_same_remote(one: BaseService, other: BaseService) -> bool:
    """Return whether two cloud services are one, under two names or not."""
    match one, other:
        case RcloneService(), RcloneService():
            return (one.remote, one.config_file) == (other.remote, other.config_file)
        case _:
            return False


def _location_error(
    slug_a: SyncEndpointSlug,
    ep_a: SyncEndpoint,
    slug_b: SyncEndpointSlug,
    ep_b: SyncEndpoint,
) -> ValueError | None:
    path_a, path_b = ep_a.subdir or "", ep_b.subdir or ""
    if path_a == path_b:
        return config_error(
            ConfigValidationErrorKind.DUPLICATE_ENDPOINT_LOCATION,
            endpoints=[slug_a, slug_b],
            volume=ep_b.volume,
            subdir=ep_b.subdir,
        )
    elif _is_nested(path_a, path_b):
        parent, child = (
            (slug_a, slug_b) if len(path_a) < len(path_b) else (slug_b, slug_a)
        )
        return config_error(
            ConfigValidationErrorKind.NESTED_ENDPOINT,
            child=child,
            parent=parent,
            volume=ep_a.volume,
        )
    else:
        return None


class Config(ConfigModel):
    """
    A whole nbkp config: credentials, SSH endpoints, volumes, services, syncs.

    Each section maps a slug to its entry. Validation fails with a pydantic
    ``ValidationError`` whose ``type`` is a :class:`ConfigValidationErrorKind`
    when a reference is unknown or a cross-section rule is broken.
    """

    credential_provider: CredentialProvider = Field(
        default=CredentialProvider.KEYRING,
        description=(
            "How the passphrases of volumes, and the credentials of syncs, are"
            " retrieved."
            " Options: keyring, prompt, env, command."
        ),
    )
    credential_command: list[str] | None = Field(
        default=None,
        description=(
            "Command template for the ``command`` credential provider."
            " ``{id}`` is replaced with the id of the secret, and a leading ``~`` in"
            " the program (the first item) is expanded."
            ' Example: ``["pass", "show", "nbkp/{id}"]``.'
        ),
    )

    ssh_endpoints: dict[SshEndpointSlug, SshEndpoint] = Field(default_factory=dict)
    volumes: dict[VolumeSlug, Volume] = Field(default_factory=dict)
    services: dict[ServiceSlug, Service] = Field(default_factory=dict)
    sync_endpoints: dict[SyncEndpointSlug, SyncEndpoint] = Field(default_factory=dict)
    syncs: dict[SyncSlug, SyncConfig] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def resolve_ssh_endpoint_extends(cls, data: object) -> object:
        """
        Flatten each raw SSH endpoint's ``extends`` chain before validation.

        A child endpoint inherits its parent's fields and overrides those it
        sets. Raises a ``circular-extends`` or ``unknown-reference`` error when
        the chain loops or names a missing endpoint.
        """
        if not is_raw_mapping(data):
            return data
        key = "ssh-endpoints" if "ssh-endpoints" in data else "ssh_endpoints"
        endpoints = data.get(key) or dict[str, Any]()
        if not is_raw_mapping(endpoints):
            return data
        resolved = {
            slug: _resolve_endpoint(endpoints, slug, (slug,)) for slug in endpoints
        }
        return {**data, key: resolved}

    @field_validator(
        "ssh_endpoints",
        "volumes",
        "services",
        "sync_endpoints",
        "syncs",
        mode="before",
    )
    @classmethod
    def inject_slugs(cls, v: object) -> object:
        """Let entries omit ``slug``: it is the key they are declared under."""
        return _inject_slugs(v)

    @field_validator("syncs", mode="before")
    @classmethod
    def default_sync_type(cls, v: object) -> object:
        """Let rsync syncs omit ``type``."""
        return _default_type(v)

    def _endpoint_slug(self, end: SyncEndSlug | None) -> SyncEndpointSlug | None:
        if end is None:
            return None
        match self.services.get(ServiceSlug(end)):
            case None:
                return SyncEndpointSlug(end)
            case RepositoryService(sync_endpoint=slug):
                return slug
            case _:
                return None

    def source_slug(self, sync: BaseSyncConfig) -> SyncEndpointSlug | None:
        """Return the slug of the sync endpoint *sync* reads from, if it has one."""
        return self._endpoint_slug(sync.source)

    def destination_slug(self, sync: BaseSyncConfig) -> SyncEndpointSlug | None:
        """
        Return the slug of the sync endpoint *sync* writes to, if it has one.

        It may be the one that holds the repository of the service it writes to.
        """
        return self._endpoint_slug(sync.destination)

    def service_slug(self, sync: BaseSyncConfig) -> ServiceSlug | None:
        """Return the slug of the service *sync* reads from or writes to, if any."""
        return next(
            (ServiceSlug(end) for end in sync.ends if end in self.services),
            None,
        )

    def source_ends(self, sync: BaseSyncConfig) -> tuple[EndSlug, ...]:
        """Return what *sync* copies from: most often one thing."""
        slug, on_service = self.source_slug(sync), self.service_end(sync)
        match sync:
            case _ if slug is not None:
                return (slug,)
            case GitSyncConfig():
                # The same server over https and ssh.
                hosts = dict.fromkeys(url.host for url in sync.urls)
                return tuple(GitServer(host) for host in hosts)
            case CommandSyncConfig():
                return (Commands(),)
            case _:
                return (on_service,) if on_service is not None else ()

    def destination_end(self, sync: BaseSyncConfig) -> EndSlug | None:
        """
        Return what *sync* copies to, if the config says it.

        For a repository on a volume, it is the sync endpoint.
        """
        slug = self.destination_slug(sync)
        return slug if slug is not None else self.service_end(sync)

    def service_end(self, sync: BaseSyncConfig) -> OnService | None:
        """Return what *sync* uses on a service, if it uses one."""
        slug = self.service_slug(sync)
        match sync:
            case _ if slug is None:
                return None
            case RcloneSyncConfig():
                return self.cloud_folder(sync)
            case RepositorySyncConfig():
                return Repository(slug)
            case _:
                return ServiceSource(slug)

    def cloud_folder(self, sync: RcloneSyncConfig) -> CloudFolder:
        """Return the cloud folder that *sync* writes to, or reads from."""
        # Not without a leading slash, which leads elsewhere on a service such as SFTP.
        path = posixpath.normpath(sync.path) if sync.path else ""
        return CloudFolder(self.service_of(sync, RcloneService).slug, path)

    @overload
    def source_endpoint(self, sync: RsyncSyncConfig) -> SyncEndpoint: ...
    @overload
    def source_endpoint(self, sync: BaseSyncConfig) -> SyncEndpoint | None: ...
    def source_endpoint(self, sync: BaseSyncConfig) -> SyncEndpoint | None:
        """Return the sync endpoint *sync* reads from, if it has one."""
        slug = self.source_slug(sync)
        return self.sync_endpoints[slug] if slug is not None else None

    @overload
    def destination_endpoint(self, sync: RsyncSyncConfig) -> SyncEndpoint: ...
    @overload
    def destination_endpoint(self, sync: BaseSyncConfig) -> SyncEndpoint | None: ...
    def destination_endpoint(self, sync: BaseSyncConfig) -> SyncEndpoint | None:
        """Return the sync endpoint *sync* writes to, if it has one."""
        slug = self.destination_slug(sync)
        return self.sync_endpoints[slug] if slug is not None else None

    def credential_ids_of(self, sync: BaseSyncConfig) -> tuple[CredentialId, ...]:
        """Return the ids of the credentials *sync* needs, its service's included."""
        slug = self.service_slug(sync)
        service = self.services[slug] if slug is not None else None
        return tuple(
            dict.fromkeys(
                [
                    *sync.credential_ids,
                    *(service.credential_ids if service is not None else ()),
                ],
            ),
        )

    def host_credential_ids_of(self, sync: BaseSyncConfig) -> tuple[CredentialId, ...]:
        """Return those of :meth:`credential_ids_of` that the host of *sync* gets."""
        # Over SSH, the token only lists the repositories, which is done from here.
        return (
            sync.credential_ids
            if isinstance(sync, ForgeSyncConfig) and sync.protocol == "ssh"
            else self.credential_ids_of(sync)
        )

    def _secret_uses(self) -> list[tuple[CredentialId, SecretFallback | None]]:
        """Return each use of a credential, with where else its secret may be."""
        return [
            *(
                (credential_id, service.secret_fallback)
                for service in self.services.values()
                for credential_id in service.credential_ids
            ),
            *(
                (credential_id, None)
                for sync in self.syncs.values()
                for credential_id in sync.credential_ids
            ),
            *(
                (passphrase_id, None)
                for vol in self.volumes.values()
                if vol.mount is not None
                for passphrase_id in vol.mount.unlock_passphrase_ids
            ),
        ]

    def known_credential_ids(self) -> tuple[CredentialId, ...]:
        """Return every credential id of the config, disabled syncs' included."""
        return tuple(dict.fromkeys(used for used, _ in self._secret_uses()))

    def secret_fallbacks(self) -> dict[CredentialId, SecretFallback]:
        """
        Map credential ids to where else their secret may be.

        An id that something else uses too is left out, a service on another server
        included: a fallback must not give its secret to what it is not meant for.
        """
        uses = self._secret_uses()
        return {
            credential_id: fallback
            for credential_id, fallback in uses
            if fallback is not None
            and all(other == fallback for used, other in uses if used == credential_id)
        }

    def service_of[S: BaseService](
        self,
        sync: ServiceSyncConfig,
        service_type: type[S],
    ) -> S:
        """
        Return the service of *sync*, which validation made sure is a *service_type*.

        Raises :class:`TypeError` for a sync without a service, or a config that was
        not validated.
        """
        slug = self.service_slug(sync)
        service = self.services[slug] if slug is not None else None
        if not isinstance(service, service_type):
            raise TypeError(slug)
        return service

    def repository_address(self, service: RepositoryService) -> str:
        """
        Return where the repository of *service* is: a path when it is on a volume.

        Raises :class:`ValueError` for a volume that is not mounted, and whose path
        nobody knows until then.
        """
        if service.repository is not None:
            return service.repository
        elif service.sync_endpoint is None:
            raise ValueError(service.slug)
        else:
            endpoint = self.sync_endpoints[service.sync_endpoint]
            volume = self.volumes[endpoint.volume]
            directory = resolve_endpoint_path(volume, endpoint.subdir)
            return posixpath.join(directory, REPOSITORY_DIR)

    def endpoints_of(self, sync: BaseSyncConfig) -> tuple[SyncEndpoint, ...]:
        """Return the sync endpoints *sync* uses, source first."""
        ends = (self.source_endpoint(sync), self.destination_endpoint(sync))
        return tuple(endpoint for endpoint in ends if endpoint is not None)

    def sync_predecessors(
        self,
        syncs: Mapping[SyncSlug, SyncConfig],
    ) -> dict[SyncSlug, set[SyncSlug]]:
        """
        Return the direct upstream syncs of each of *syncs*.

        A sync B depends on sync A when A writes the endpoint that B reads, on a volume
        or on a service.
        """
        written = {slug: self.destination_end(sync) for slug, sync in syncs.items()}
        return {
            slug: {
                writer
                for writer, end in written.items()
                if end is not None
                and writer != slug
                and any(self._is_read_as(end, read) for read in self.source_ends(sync))
            }
            for slug, sync in syncs.items()
        }

    def _is_read_as(self, written: EndSlug, read: EndSlug) -> bool:
        """Return whether a sync that reads *read* gets what is *written*."""
        match written, read:
            case CloudFolder(), CloudFolder():
                # Nothing keeps one from being in the other, as it does on a volume.
                services = self.services[written.service], self.services[read.service]
                return _is_same_remote(*services) and written.overlaps(read)
            case _:
                return written == read

    def in_place_snapshots(self) -> list[InPlaceSnapshots]:
        """Return the in-place snapshots that the config asks for."""
        return resolve_in_place_snapshots(
            {slug: volume.in_place_snapshots for slug, volume in self.volumes.items()},
            self.sync_endpoints,
            self.syncs,
            self.destination_slug,
        )

    def endpoints_without_snapshots(self) -> list[SyncEndpoint]:
        """
        Return the sync endpoints whose folder would be better off with snapshots.

        That is what an enabled sync copies further, or fills from a service, which may
        be the only copy there is.
        """
        anything = VolumeInPlaceSnapshotsConfig(engine="reflink")
        have_some = {snapshots.source.slug for snapshots in self.in_place_snapshots()}
        return [
            snapshots.source
            for snapshots in resolve_in_place_snapshots(
                dict.fromkeys(self.volumes, anything),
                self.sync_endpoints,
                self.syncs,
                self.destination_slug,
            )
            if snapshots.source.slug not in have_some
            and any(
                sync.enabled and self._needs_snapshots_of(snapshots.source.slug, sync)
                for sync in self.syncs.values()
            )
        ]

    def _needs_snapshots_of(self, slug: SyncEndpointSlug, sync: BaseSyncConfig) -> bool:
        """Return whether *sync* copies *slug* further, or fills it from a service."""
        # Not one that holds a repository, which has its own history.
        return (sync.source == slug and sync.reads_in_place_snapshots) or (
            sync.destination == slug and self.service_slug(sync) is not None
        )

    def with_in_place_snapshots(self) -> Config:
        """
        Return the config with a sync for each folder that has in-place snapshots.

        The syncs that read such a folder then read where its snapshots are. Loading a
        config does this, so that every command sees the same syncs. The result is not
        validated again, as only a derived config may hold such a sync.
        """
        derived = {
            snapshots.source.slug: derive_in_place_snapshots(snapshots)
            for snapshots in self.in_place_snapshots()
            if snapshots.sync_slug not in self.syncs
        }
        return self.model_copy(
            update={
                "sync_endpoints": {
                    **self.sync_endpoints,
                    **{endpoint.slug: endpoint for endpoint, _ in derived.values()},
                },
                "syncs": {
                    **{sync.slug: sync for _, sync in derived.values()},
                    **{
                        slug: sync.model_copy(
                            update={"source": derived[source][0].slug},
                        )
                        if (source := self.source_slug(sync)) is not None
                        and source in derived
                        and sync.reads_in_place_snapshots
                        else sync
                        for slug, sync in self.syncs.items()
                    },
                },
            },
        )

    def snapshotted_endpoints(self) -> list[SyncEndpoint]:
        """Return the sync endpoints that a derived sync takes snapshots of."""
        return [
            self.sync_endpoints[sync.source]
            for sync in self.syncs.values()
            if isinstance(sync, InPlaceSnapshotSyncConfig)
        ]

    def with_in_place_snapshots_of(self, syncs: Sequence[SyncSlug]) -> list[SyncSlug]:
        """
        Return *syncs*, and those that take the in-place snapshots that go with them.

        Without the snapshot of what a selected sync reads, it would copy the folder as
        it was at the last run. That is right for a folder that a sync left out here
        writes: it may be half written, and its last snapshot is not.
        """
        selected = [self.syncs[slug] for slug in syncs]
        read = {sync.source for sync in selected}
        written = {self.destination_slug(sync) for sync in selected}
        written_by_any = {self.destination_slug(sync) for sync in self.syncs.values()}
        taking = [
            sync.slug
            for sync in self.syncs.values()
            if isinstance(sync, InPlaceSnapshotSyncConfig)
            and (
                sync.source in written
                or (sync.destination in read and sync.source not in written_by_any)
            )
        ]
        return list(dict.fromkeys([*taking, *syncs]))

    def only_in_place_snapshots(
        self,
        slugs: Collection[SyncEndpointSlug],
    ) -> Config:
        """
        Return the config with only the syncs that take the snapshots of *slugs*.

        And with only what those use, so that no other drive is mounted or checked: a
        disk image needs the drive it is on. They
        are enabled: somebody asks for them, whether or not a sync runs with them.
        """
        syncs = {
            slug: sync.model_copy(update={"enabled": True})
            for slug, sync in self.syncs.items()
            if isinstance(sync, InPlaceSnapshotSyncConfig) and sync.source in slugs
        }
        endpoints = {ep.slug: ep for s in syncs.values() for ep in self.endpoints_of(s)}
        used = {ep.volume for ep in endpoints.values()}
        needed = with_holders(self.volumes, used)
        volumes = {s: volume for s, volume in self.volumes.items() if s in needed}
        return _without_orphan_ssh_endpoints(
            self.model_copy(
                update={
                    "syncs": syncs,
                    "sync_endpoints": endpoints,
                    "volumes": volumes,
                    "services": {},
                },
            ),
        )

    def known_locations(self) -> list[str]:
        """Return every location any SSH endpoint declares, sorted, without repeats."""
        return sorted(
            {loc for ep in self.ssh_endpoints.values() for loc in ep.location_list},
        )

    def orphan_ssh_endpoints(self) -> list[SshEndpointSlug]:
        """
        Return the slugs of SSH endpoints nothing uses, sorted.

        An endpoint is used when a remote volume lists it, or another endpoint
        jumps through it or extends it.
        """
        used = {
            ref
            for vol in self.volumes.values()
            if isinstance(vol, RemoteVolume)
            for ref in [vol.ssh_endpoint, *(vol.ssh_endpoints or [])]
        } | {
            ref
            for ep in self.ssh_endpoints.values()
            for ref in [
                *ep.proxy_jump_chain,
                *([ep.extends] if ep.extends is not None else []),
            ]
        }
        return sorted(set(self.ssh_endpoints) - used)

    def orphan_volumes(self) -> list[VolumeSlug]:
        """
        Return the slugs of volumes no sync endpoint is on, sorted.

        A volume that can hold the disk image of one in use is in use too.
        """
        used = {ep.volume for ep in self.sync_endpoints.values()}
        needed = with_holders(self.volumes, used)
        possible = possible_holders(self.volumes)
        return sorted(
            set(self.volumes).difference(needed, *(possible[s] for s in needed)),
        )

    def orphan_services(self) -> list[ServiceSlug]:
        """Return the slugs of services no sync uses, sorted."""
        used = {end for sync in self.syncs.values() for end in sync.ends}
        return sorted(set(self.services) - used)

    def orphan_sync_endpoints(self) -> list[SyncEndpointSlug]:
        """Return the slugs of sync endpoints no sync reads or writes, sorted."""
        used = {
            ep.slug for sync in self.syncs.values() for ep in self.endpoints_of(sync)
        }
        return sorted(set(self.sync_endpoints) - used)

    @model_validator(mode="after")
    def validate_cross_references(self) -> Config:
        """
        Check the rules that span sections, and return the config unchanged.

        Raises the first failure, as a pydantic error whose ``type`` is a
        :class:`ConfigValidationErrorKind`. Checks run in order, so the later
        ones may index sections by references the earlier ones verified.
        """
        _raise_first(
            error
            for check in (
                self._unknown_proxy_jump_errors,
                self._circular_proxy_jump_errors,
                self._volume_reference_errors,
                self._same_image_volume_errors,
                self._on_volume_host_errors,
                self._circular_image_errors,
                self._sync_endpoint_location_errors,
                self._shared_slug_errors,
                self._service_reference_errors,
                self._sync_reference_errors,
                self._derived_sync_type_errors,
                self._service_end_errors,
                self._service_type_errors,
                self._rclone_option_errors,
                self._database_errors,
                self._forge_owner_errors,
                self._forge_nested_owner_errors,
                self._self_sync_errors,
                self._shared_destination_errors,
                self._shared_rclone_path_errors,
                self._repository_errors,
                self._cyclic_dependency_errors,
                self._in_place_snapshot_errors,
                self._cross_server_errors,
                self._sync_across_hosts_errors,
                self._hard_link_destination_errors,
                self._credentials_on_remote_errors,
                self._config_files_on_remote_errors,
                self._remote_merge_filter_errors,
                self._credential_errors,
                self._passphrase_env_var_errors,
            )
            for error in check()
        )
        return self

    def _unknown_proxy_jump_errors(self) -> Iterator[ValueError]:
        return (
            _unknown_reference(ReferenceKind.PROXY_JUMP, slug, hop)
            for slug, server in self.ssh_endpoints.items()
            for hop in server.proxy_jump_chain
            if hop not in self.ssh_endpoints
        )

    def _circular_proxy_jump_errors(self) -> Iterator[ValueError]:
        return (
            config_error(ConfigValidationErrorKind.CIRCULAR_PROXY_JUMP, endpoint=slug)
            for slug in self.ssh_endpoints
            if self._has_proxy_cycle(slug, frozenset())
        )

    def _has_proxy_cycle(
        self,
        slug: SshEndpointSlug,
        visited: frozenset[SshEndpointSlug],
    ) -> bool:
        return slug in visited or any(
            self._has_proxy_cycle(hop, visited | {slug})
            for hop in self.ssh_endpoints[slug].proxy_jump_chain
        )

    def _volume_reference_errors(self) -> Iterator[ValueError]:
        yield from (
            _unknown_reference(ReferenceKind.SSH_ENDPOINT, vol_slug, ref)
            for vol_slug, vol in self.volumes.items()
            if isinstance(vol, RemoteVolume)
            for ref in [vol.ssh_endpoint, *(vol.ssh_endpoints or [])]
            if ref not in self.ssh_endpoints
        )
        yield from (
            _unknown_reference(ReferenceKind.VOLUME, ep_slug, ep.volume)
            for ep_slug, ep in self.sync_endpoints.items()
            if ep.volume not in self.volumes
        )
        yield from (
            _unknown_reference(ReferenceKind.ON_VOLUME, slug, holder)
            for slug, volume in self.volumes.items()
            if (holder := on_volume_of(volume)) is not None
            and holder not in self.volumes
        )

    def _same_image_volume_errors(self) -> Iterator[ValueError]:
        located = [
            (slug, image, volume.mount)
            for slug, volume in self.volumes.items()
            if volume.mount is not None
            and (image := image_location(volume)) is not None
        ]
        return (
            config_error(
                ConfigValidationErrorKind.SAME_IMAGE_VOLUME,
                volumes=[slug_a, slug_b],
                image=image_a.path,
            )
            for (slug_a, image_a, mount_a), (slug_b, image_b, mount_b) in combinations(
                located,
                2,
            )
            if image_a == image_b and in_same_place(mount_a, mount_b)
        )

    def _on_volume_host_errors(self) -> Iterator[ValueError]:
        return (
            config_error(
                ConfigValidationErrorKind.ON_VOLUME_OF_OTHER_HOST,
                volume=slug,
                holder=holder,
            )
            for slug, volume in self.volumes.items()
            if (holder := on_volume_of(volume)) is not None
            and endpoint_of(volume) != endpoint_of(self.volumes[holder])
        )

    def _circular_image_errors(self) -> Iterator[ValueError]:
        try:
            TopologicalSorter(holders(self.volumes)).prepare()
        except CycleError as e:
            yield config_error(
                ConfigValidationErrorKind.CIRCULAR_IMAGES,
                cycle=list(e.args[1]),
            )

    def _sync_endpoint_location_errors(self) -> Iterator[ValueError]:
        candidates = (
            _location_error(slug_a, ep_a, slug_b, ep_b)
            for (slug_a, ep_a), (slug_b, ep_b) in combinations(
                self.sync_endpoints.items(),
                2,
            )
            if ep_a.volume == ep_b.volume
        )
        return (error for error in candidates if error is not None)

    def _shared_slug_errors(self) -> Iterator[ValueError]:
        return (
            config_error(ConfigValidationErrorKind.SHARED_SLUG, slug=slug)
            for slug in self.services
            if slug in self.sync_endpoints
        )

    def _service_reference_errors(self) -> Iterator[ValueError]:
        return (
            _unknown_reference(ReferenceKind.SYNC_ENDPOINT, slug, service.sync_endpoint)
            for slug, service in self.services.items()
            if isinstance(service, RepositoryService)
            and service.sync_endpoint is not None
            and service.sync_endpoint not in self.sync_endpoints
        )

    def _sync_reference_errors(self) -> Iterator[ValueError]:
        return (
            _unknown_reference(role, sync_slug, ref)
            for sync_slug, sync in self.syncs.items()
            for role, ref in (
                (ReferenceKind.SOURCE, sync.source),
                (ReferenceKind.DESTINATION, sync.destination),
            )
            if ref is not None
            and ref not in self.sync_endpoints
            and ref not in self.services
        )

    def _derived_sync_type_errors(self) -> Iterator[ValueError]:
        return (
            config_error(
                ConfigValidationErrorKind.DERIVED_SYNC_TYPE,
                sync=sync_slug,
                sync_type=sync.type,
            )
            for sync_slug, sync in self.syncs.items()
            if isinstance(sync, InPlaceSnapshotSyncConfig)
        )

    def _in_place_snapshot_errors(self) -> Iterator[ValueError]:
        return in_place_snapshot_errors(
            self.in_place_snapshots(),
            self.sync_endpoints,
            self.services,
            self.syncs,
        )

    def _service_end_errors(self) -> Iterator[ValueError]:
        yield from (
            config_error(
                ConfigValidationErrorKind.SERVICE_AT_WRONG_END,
                sync=sync.slug,
                sync_type=sync.type,
                end=end,
                service=slug,
            )
            for sync in self.syncs.values()
            for end, slug in (
                ("source", sync.source),
                ("destination", sync.destination),
            )
            if slug in self.services and end not in sync.service_ends
        )
        yield from (
            config_error(ConfigValidationErrorKind.RCLONE_DIRECTION, sync=sync.slug)
            for sync in self.syncs.values()
            if isinstance(sync, RcloneSyncConfig)
            and (sync.source in self.services) == (sync.destination in self.services)
        )
        yield from (
            config_error(
                ConfigValidationErrorKind.SYNC_WITHOUT_SERVICE,
                sync=sync.slug,
                sync_type=sync.type,
                end=sync.service_ends[0],
                service_types=list(sync.service_types),
            )
            for sync in self.syncs.values()
            if isinstance(sync, ServiceSyncConfig)
            and sync.needs_service
            and self.service_slug(sync) is None
        )

    def _service_type_errors(self) -> Iterator[ValueError]:
        return (
            config_error(
                ConfigValidationErrorKind.SERVICE_TYPE,
                sync=sync_slug,
                sync_type=sync.type,
                service=slug,
                service_type=service.type,
            )
            for sync_slug, sync in self.syncs.items()
            if isinstance(sync, ServiceSyncConfig)
            and (slug := self.service_slug(sync)) is not None
            and (service := self.services[slug]).type not in sync.service_types
        )

    def _rclone_option_errors(self) -> Iterator[ValueError]:
        for sync in self.syncs.values():
            if not isinstance(sync, RcloneSyncConfig):
                continue
            is_export = self.source_slug(sync) is not None
            if sync.source_subdir is not None and not is_export:
                yield config_error(
                    ConfigValidationErrorKind.RCLONE_SUBDIR_OF_SERVICE,
                    sync=sync.slug,
                )
            if sync.unsafe_share_folder_with and not (
                is_export
                and all(
                    other != sync.slug and self._is_rclone_export(other)
                    for other in sync.unsafe_share_folder_with
                )
            ):
                yield config_error(
                    ConfigValidationErrorKind.RCLONE_SHARES_NO_FOLDER,
                    sync=sync.slug,
                )
            service = self.service_of(sync, RcloneService)
            if service.read_only and is_export:
                yield config_error(
                    ConfigValidationErrorKind.RCLONE_READ_ONLY,
                    sync=sync.slug,
                    service=service.slug,
                )

    def _is_rclone_export(self, slug: SyncSlug) -> bool:
        sync = self.syncs.get(slug)
        return isinstance(sync, RcloneSyncConfig) and self.source_slug(sync) is not None

    def _database_errors(self) -> Iterator[ValueError]:
        for sync in self.syncs.values():
            if not isinstance(sync, DatabaseSyncConfig):
                continue
            # SQLite has no server to list them.
            is_file = self.source_slug(sync) is not None
            if is_file and not sync.databases:
                yield config_error(
                    ConfigValidationErrorKind.DATABASE_WHAT_TO_DUMP,
                    sync=sync.slug,
                )
            yield from (
                config_error(
                    ConfigValidationErrorKind.INVALID_DATABASE_NAME,
                    sync=sync.slug,
                    name=name,
                    is_file=is_file,
                )
                for name in sync.databases
                if (
                    {"", ".", ".."} & {*name.split("/")}
                    if is_file
                    else "/" in name or name.startswith(".")
                )
            )

    def _forge_owner_errors(self) -> Iterator[ValueError]:
        return (
            config_error(
                ConfigValidationErrorKind.FORGE_WHOSE_REPOSITORIES,
                sync=sync_slug,
                service=sync.source,
            )
            for sync_slug, sync in self.syncs.items()
            if isinstance(sync, ForgeSyncConfig)
            and not sync.owners
            and self.services[sync.source].credential_id is None
        )

    def _forge_nested_owner_errors(self) -> Iterator[ValueError]:
        return (
            config_error(
                ConfigValidationErrorKind.FORGE_NESTED_OWNER,
                owner=owner,
                service=sync.source,
            )
            for sync in self.syncs.values()
            if isinstance(sync, ForgeSyncConfig)
            and not self.service_of(sync, ForgeService).has_nested_owners
            for owner in sync.owners
            if "/" in owner
        )

    def _self_sync_errors(self) -> Iterator[ValueError]:
        return (
            config_error(
                ConfigValidationErrorKind.SELF_SYNC,
                sync=sync_slug,
                endpoint=sync.source,
            )
            for sync_slug, sync in self.syncs.items()
            if sync.source is not None and sync.source == self.destination_slug(sync)
        )

    def _shared_destination_errors(self) -> Iterator[ValueError]:
        return (
            config_error(
                ConfigValidationErrorKind.SHARED_DESTINATION,
                syncs=[slug_a, slug_b],
                endpoint=destination,
            )
            for (slug_a, sync_a), (slug_b, sync_b) in combinations(
                self.syncs.items(),
                2,
            )
            if (destination := self.destination_slug(sync_a)) is not None
            and destination == self.destination_slug(sync_b)
            # Each adds its own snapshots to a repository, and deletes no other.
            and not (
                isinstance(sync_a, RepositorySyncConfig)
                and isinstance(sync_b, RepositorySyncConfig)
                and sync_a.destination == sync_b.destination
            )
        )

    def _shared_rclone_path_errors(self) -> Iterator[ValueError]:
        # Each run deletes what its source lacks, so two exports, one into a folder
        # below that of the other, would keep deleting each other's files. Whether two
        # can be in the same folder is found out when it is checked, as two remotes can
        # lead to one folder too.
        exports = [
            (sync, self.service_of(sync, RcloneService))
            for sync in self.syncs.values()
            if isinstance(sync, RcloneSyncConfig) and self.source_slug(sync) is not None
        ]
        return (
            config_error(
                ConfigValidationErrorKind.RCLONE_SHARED_PATH,
                syncs=[sync_a.slug, sync_b.slug],
                paths=[f"{service_a.remote}:{sync.path}" for sync in (sync_a, sync_b)],
            )
            for (sync_a, service_a), (sync_b, service_b) in combinations(exports, 2)
            if _is_same_remote(service_a, service_b)
            and sync_a.path_segments != sync_b.path_segments
            and _is_nested(
                "/".join(sync_a.path_segments),
                "/".join(sync_b.path_segments),
            )
        )

    def _repository_errors(self) -> Iterator[ValueError]:
        return (
            config_error(
                ConfigValidationErrorKind.REPOSITORY_WITH_SNAPSHOTS,
                service=service.slug,
                endpoint=service.sync_endpoint,
            )
            for service in self.services.values()
            if isinstance(service, RepositoryService)
            and service.sync_endpoint is not None
            and self.sync_endpoints[service.sync_endpoint].snapshot_mode != "none"
        )

    def _cyclic_dependency_errors(self) -> Iterator[ValueError]:
        # Checked here, not only when the syncs are ordered, so that a cycle
        # is a config error reported before anything is mounted or synced.
        try:
            TopologicalSorter(self.sync_predecessors(self.syncs)).prepare()
        except CycleError as e:
            yield config_error(
                ConfigValidationErrorKind.CYCLIC_DEPENDENCY,
                cycle=list(e.args[1]),
            )

    def _cross_server_errors(self) -> Iterator[ValueError]:
        volume_pairs = (
            (
                sync_slug,
                self.volumes[self.source_endpoint(sync).volume],
                self.volumes[self.destination_endpoint(sync).volume],
            )
            for sync_slug, sync in self.syncs.items()
            if isinstance(sync, RsyncSyncConfig)
        )
        # The run reaches both paths through the destination's resolved
        # endpoint. Resolution picks from each volume's candidate list on its
        # own, so only identical lists are sure to land on the same endpoint:
        # comparing the primaries alone would let a LAN/WAN pair diverge.
        return (
            config_error(
                ConfigValidationErrorKind.CROSS_SERVER_SYNC,
                sync=sync_slug,
                source_endpoints=src_vol.endpoint_candidates,
                destination_endpoints=dst_vol.endpoint_candidates,
            )
            for sync_slug, src_vol, dst_vol in volume_pairs
            if isinstance(src_vol, RemoteVolume)
            and isinstance(dst_vol, RemoteVolume)
            and src_vol.endpoint_candidates != dst_vol.endpoint_candidates
        )

    def _sync_across_hosts_errors(self) -> Iterator[ValueError]:
        # Such an engine runs on one host, so it needs both directories there. The
        # candidates are compared as for rsync, see _cross_server_errors.
        return (
            config_error(ConfigValidationErrorKind.SYNC_ACROSS_HOSTS, sync=sync_slug)
            for sync_slug, sync in self.syncs.items()
            if isinstance(sync, HostSyncConfig)
            and len({self._host_key(ep) for ep in self.endpoints_of(sync)}) > 1
        )

    def _host_key(self, endpoint: SyncEndpoint) -> tuple[SshEndpointSlug, ...]:
        """Return what tells the host of *endpoint* apart; empty for this machine."""
        volume = self.volumes[endpoint.volume]
        return (
            tuple(volume.endpoint_candidates)
            if isinstance(volume, RemoteVolume)
            else ()
        )

    def _hard_link_destination_errors(self) -> Iterator[ValueError]:
        # A hard-link snapshot shares its unchanged files with the older ones, so a
        # command that edits a file in place would change them too. rclone does it when
        # only the modification time of a file differs.
        return (
            config_error(
                ConfigValidationErrorKind.HARD_LINK_DESTINATION,
                sync=sync_slug,
                endpoint=destination.slug,
            )
            for sync_slug, sync in self.syncs.items()
            if isinstance(sync, CommandSyncConfig | RcloneSyncConfig)
            and (destination := self.destination_endpoint(sync)) is not None
            and destination.snapshot_mode == "hard-link"
        )

    def _credentials_on_remote_errors(self) -> Iterator[ValueError]:
        # A password or a token opens something that is not on that host, so whoever
        # breaks into the host must not gain it unless the user accepted that.
        return (
            config_error(
                ConfigValidationErrorKind.CREDENTIALS_ON_REMOTE,
                sync=sync_slug,
                credential_ids=sorted(self.host_credential_ids_of(sync)),
            )
            for sync_slug, sync in self.syncs.items()
            if isinstance(sync, HostSyncConfig)
            and self.host_credential_ids_of(sync)
            and not sync.allow_remote
            and any(self._host_key(ep) for ep in self.endpoints_of(sync))
        )

    def _config_files_on_remote_errors(self) -> Iterator[ValueError]:
        # Nothing tells whether a file holds a secret, so sending one is accepted as
        # sending a secret is.
        return (
            config_error(
                ConfigValidationErrorKind.CONFIG_FILES_ON_REMOTE,
                sync=sync_slug,
                files=sorted(sync.config_files.values()),
            )
            for sync_slug, sync in self.syncs.items()
            if isinstance(sync, CommandSyncConfig)
            and sync.config_files
            and not sync.allow_remote
            and any(self._host_key(ep) for ep in self.endpoints_of(sync))
        )

    def _remote_merge_filter_errors(self) -> Iterator[ValueError]:
        # A remote-to-remote sync runs rsync on the server, so rsync would open
        # the merge file there, at a path resolved on the orchestrator (with its
        # ~ expanded): a file that is missing there, or a different one.
        return (
            config_error(
                ConfigValidationErrorKind.REMOTE_MERGE_FILTER,
                sync=sync_slug,
                rules=list(rules),
            )
            for sync_slug, sync in self.syncs.items()
            if isinstance(sync, RsyncSyncConfig)
            and isinstance(
                self.volumes[self.source_endpoint(sync).volume],
                RemoteVolume,
            )
            and isinstance(
                self.volumes[self.destination_endpoint(sync).volume],
                RemoteVolume,
            )
            and (rules := sync.merge_file_rules())
        )

    def _passphrase_env_var_errors(self) -> Iterator[ValueError]:
        credential_ids = sorted(
            {
                *(
                    passphrase_id
                    for vol in self.volumes.values()
                    if vol.mount is not None
                    for passphrase_id in vol.mount.unlock_passphrase_ids
                ),
                *(
                    credential_id
                    for sync in self.syncs.values()
                    for credential_id in self.credential_ids_of(sync)
                ),
            },
        )
        ids_by_var = {
            var: [cid for cid in credential_ids if passphrase_env_var(cid) == var]
            for var in dict.fromkeys(map(passphrase_env_var, credential_ids))
        }
        return (
            config_error(
                ConfigValidationErrorKind.PASSPHRASE_ENV_VAR_COLLISION,
                credential_ids=ids,
                env_var=var,
            )
            for var, ids in ids_by_var.items()
            if self.credential_provider == CredentialProvider.ENV and len(ids) > 1
        )

    def _credential_errors(self) -> Iterator[ValueError]:
        missing_command = (
            self.credential_provider == CredentialProvider.COMMAND
            and self.credential_command is None
        )
        missing_placeholder = self.credential_command is not None and not any(
            "{id}" in part for part in self.credential_command
        )
        return iter(
            [
                *(
                    [
                        config_error(
                            ConfigValidationErrorKind.CREDENTIAL_COMMAND_REQUIRED,
                        ),
                    ]
                    if missing_command
                    else []
                ),
                *(
                    [
                        config_error(
                            ConfigValidationErrorKind.CREDENTIAL_COMMAND_PLACEHOLDER,
                        ),
                    ]
                    if missing_placeholder
                    else []
                ),
            ],
        )


def _without_orphan_ssh_endpoints(config: Config) -> Config:
    orphans = config.orphan_ssh_endpoints()
    if not orphans:
        return config
    used = {s: ep for s, ep in config.ssh_endpoints.items() if s not in orphans}
    # What only an orphan jumps through is one now.
    return _without_orphan_ssh_endpoints(
        config.model_copy(update={"ssh_endpoints": used}),
    )
