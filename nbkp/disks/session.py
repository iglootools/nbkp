"""
The mount session around a command: run lock, passphrases, mount, then umount.

The phases every command that touches the drives goes through, in order
(:func:`managed_session`):

1. take the run lock, when the command writes to a destination or mounts a drive;
2. retrieve every configured passphrase (see :func:`credentials.prefetch_credentials`);
3. unlock and mount the mount-managed volumes;
4. run the command's own work, inside the ``with`` block;
5. umount and lock the volumes, as their umount policy asks, however the block ends;
6. clear the cached passphrases and release the lock.

Display-agnostic: the caller follows the phases through a :class:`MountObserver`,
and reports a lock held elsewhere (:class:`~nbkp.runlock.RunLockError`) its own way.

Below :func:`managed_session` are phases 2 to 5 alone, for callers that bring their
own passphrase function and take no lock (:func:`managed_mount`), and phases 2 and 3
alone, for ``disks mount``, which never umounts (:func:`mount_phase`). Mounting one
volume is :mod:`.mounting`'s.
"""

from collections.abc import Callable, Generator, Mapping
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Protocol

from nbkp.config import (
    Config,
    CredentialId,
    UmountPolicy,
    VolumeSlug,
    container_location,
    image_location,
)
from nbkp.credentials import (
    CommandFn,
    CredentialFn,
    CredentialPrefetch,
    PromptFn,
    build_credential_fn,
    prefetch_credentials,
)
from nbkp.disks.mounting import mount_volumes, umount_volumes
from nbkp.disks.status import managed_volumes
from nbkp.mountengine.observation import (
    MountObservation,
    apply_effective_paths,
    build_mount_observations,
)
from nbkp.mountengine.restore import (
    FoundState,
    UmountGoals,
    found_with_container,
    found_with_image,
    plan_umount,
)
from nbkp.mountengine.results import MountResult, UmountResult
from nbkp.remote.dispatch import VolumeCommandRunner, run_on_volume
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.runlock import RunLockFn, is_run_lock_needed


class SessionPorts(Protocol):
    """
    The host I/O a mount session needs.

    ``cliwiring.runtime.Runtime`` provides it, and a test passes fakes.
    """

    @property
    def run(self) -> VolumeCommandRunner:
        """Run a command on the host holding a volume (probes, udisks)."""
        ...

    @property
    def environ(self) -> Mapping[str, str]:
        """Return the environment the ``env`` credential provider reads."""
        ...

    @property
    def run_credential_command(self) -> CommandFn:
        """Run the ``command`` credential provider's command."""
        ...

    @property
    def prompt_credential(self) -> PromptFn:
        """Ask the operator for a passphrase (``prompt`` credential provider)."""
        ...

    @property
    def run_lock(self) -> RunLockFn:
        """Hold the run lock at a path."""
        ...

    def run_lock_path(self) -> Path:
        """Return where the run lock lives."""
        ...


class MountObserver:
    """
    Hooks a caller gets as a mount session advances; each does nothing by default.

    Subclass it and override the hooks you need.
    """

    def on_prefetch_start(self, passphrase_id: CredentialId) -> None:
        """Note that the passphrase *passphrase_id* is about to be retrieved."""

    def on_prefetch_end(
        self,
        passphrase_id: CredentialId,
        result: CredentialPrefetch,
    ) -> None:
        """Note how retrieving *passphrase_id* went."""

    def on_mount_start(self, slug: VolumeSlug) -> None:
        """Note that volume *slug* is about to be unlocked and mounted."""

    def on_mount_end(self, slug: VolumeSlug, result: MountResult) -> None:
        """Note how mounting volume *slug* went."""

    def on_mounted(
        self,
        config: Config,
        observations: Mapping[VolumeSlug, MountObservation],
    ) -> None:
        """
        Note that the mount phase is over.

        *config* has the discovered mountpoints filled in; *observations* hold what
        mounting observed per volume.
        """

    def on_umount_start(self, slug: VolumeSlug) -> None:
        """Note that volume *slug* is about to be unmounted and locked."""

    def on_umount_end(self, slug: VolumeSlug, result: UmountResult) -> None:
        """Note how unmounting volume *slug* went."""


@dataclass(frozen=True)
class MountedSession:
    """What a mount session yields to its block."""

    config: Config
    """The config with the discovered mountpoints filled in (see
    :func:`mountengine.observation.apply_effective_paths`): use it, not the original."""
    observations: Mapping[VolumeSlug, MountObservation]
    """What mounting observed per volume, for preflight to reuse."""
    credential_fn: CredentialFn
    """Retrieves a credential, from the session's cache once it was retrieved."""
    umount_results: list[UmountResult] = field(default_factory=list[UmountResult])
    """Filled as the volumes are unmounted, after the block: read it once the
    ``with`` statement is over."""


@contextmanager
def managed_session(
    config: Config,
    resolved: ResolvedEndpoints,
    ports: SessionPorts,
    observer: MountObserver | None = None,
    *,
    writes: bool,
    mount: bool = True,
    umount: UmountPolicy | None = None,
) -> Generator[MountedSession]:
    """
    Hold the run lock, mount the drives for the block, then umount them.

    *writes* says whether the block modifies a destination (a sync, a prune). The run
    lock is held from before the first mount to after the last umount when the block
    writes, or when it mounts a drive (*mount* is on and a mount-managed volume is in
    scope). Raises :class:`~nbkp.runlock.RunLockError`, before anything is mounted,
    when another command holds it.

    *mount* ``False`` skips both mounting and umounting. *umount* overrides the umount
    policy of every volume (``run --umount``).
    """
    watch = observer if observer is not None else MountObserver()
    with ExitStack() as stack:
        if is_run_lock_needed(
            writes=writes,
            # Without mount nothing is umounted either, and with no
            # mount-managed volume in scope nothing is mounted.
            mounts_drives=mount and bool(managed_volumes(config, resolved)),
        ):
            stack.enter_context(ports.run_lock(ports.run_lock_path()))
        credential_fn, cache = build_credential_fn(
            config.credential_provider,
            config.credential_command,
            prompt=ports.prompt_credential,
            environ=ports.environ,
            run=ports.run_credential_command,
            fallbacks=config.secret_fallbacks(),
        )
        stack.callback(cache.clear)
        umount_results: list[UmountResult] = []
        with managed_mount(
            config,
            resolved,
            credential_fn,
            mount=mount,
            umount=umount,
            on_prefetch_start=watch.on_prefetch_start,
            on_prefetch_end=watch.on_prefetch_end,
            on_mount_start=watch.on_mount_start,
            on_mount_end=watch.on_mount_end,
            on_umount_start=watch.on_umount_start,
            on_umount_end=_collecting(umount_results, watch.on_umount_end),
            run=ports.run,
        ) as (mounted_config, observations):
            watch.on_mounted(mounted_config, observations)
            yield MountedSession(
                mounted_config,
                observations,
                credential_fn,
                umount_results,
            )


def _collecting(
    results: list[UmountResult],
    then: Callable[[VolumeSlug, UmountResult], None],
) -> Callable[[VolumeSlug, UmountResult], None]:
    def on_umount_end(slug: VolumeSlug, result: UmountResult) -> None:
        results.append(result)
        then(slug, result)

    return on_umount_end


@contextmanager
def managed_mount(
    config: Config,
    resolved: ResolvedEndpoints,
    passphrase_fn: CredentialFn,
    *,
    mount: bool = True,
    umount: UmountPolicy | None = None,
    names: list[VolumeSlug] | None = None,
    on_prefetch_start: Callable[[CredentialId], None] | None = None,
    on_prefetch_end: Callable[[CredentialId, CredentialPrefetch], None] | None = None,
    on_mount_start: Callable[[VolumeSlug], None] | None = None,
    on_mount_end: Callable[[VolumeSlug, MountResult], None] | None = None,
    on_umount_start: Callable[[VolumeSlug], None] | None = None,
    on_umount_end: Callable[[VolumeSlug, UmountResult], None] | None = None,
    run: VolumeCommandRunner = run_on_volume,
) -> Generator[tuple[Config, dict[VolumeSlug, MountObservation]]]:
    """
    Context manager that mounts volumes on entry and umounts on exit.

    Yields ``(resolved_config, mount_observations)``.  ``resolved_config`` is
    *config* with discovered mountpoints filled in for mount-managed volumes
    that omitted ``path`` (see :func:`mountengine.observation.apply_effective_paths`)
    — downstream consumers should use it instead of the original config.
    Observations capture the runtime state discovered during mount so that
    preflight checks can reuse it instead of re-probing.

    Parameters
    ----------
    config:
        The loaded config.
    resolved:
        The SSH endpoint resolution chose for each remote volume.
    passphrase_fn:
        Callable that returns a passphrase for a given passphrase-id.
        The caller is responsible for cache management (see
        ``credentials.build_credential_fn``).  Before any device is touched,
        it is called once for *every* configured passphrase-id so that all
        credential-store access — and any approval it prompts for — happens
        up front (see :func:`credentials.prefetch_credentials`).
    mount:
        When ``False`` (or no volumes have mount config), mounting and
        umounting are both skipped.
    umount:
        The umount policy of every volume, instead of the one in its config.
    names:
        When set, only mount/umount these volume names.  Passphrase
        prefetching ignores this filter on purpose.
    on_prefetch_start:
        Called before each passphrase retrieval in the prefetch phase.
    on_prefetch_end:
        Called after each passphrase retrieval in the prefetch phase.
    on_mount_start:
        Called before each volume is mounted.
    on_mount_end:
        Called after each volume is mounted, with its result.
    on_umount_start:
        Called before each volume is umounted.
    on_umount_end:
        Called after each volume is umounted, with its result.
    run:
        Runs the device probes and ``udisksctl`` commands on the volume's
        host: :func:`remote.dispatch.run_on_volume` unless a test injects one.

    """
    do_mount = mount and any(v.mount is not None for v in config.volumes.values())
    unreached: set[VolumeSlug] = set()
    found: dict[VolumeSlug, FoundState] = {}
    results: list[MountResult] = []

    def note_found(slug: VolumeSlug, state: FoundState) -> None:
        # The first state only: a redone step finds what the first try left.
        found.setdefault(slug, state)

    def note_mount_end(slug: VolumeSlug, result: MountResult) -> None:
        if not result.host_answered:
            unreached.add(slug)
        results.append(result)
        if on_mount_end is not None:
            on_mount_end(slug, result)

    # The ``try`` covers prefetch and mounting, not just the body: a Ctrl-C or
    # a callback exception half-way through mounting must still umount/lock
    # the drives it had already unlocked. ``found`` holds their state from before
    # the unlock, so it is right however far mounting got.
    try:
        yield (
            _mount_phase(
                config,
                resolved,
                passphrase_fn,
                names=names,
                on_prefetch_start=on_prefetch_start,
                on_prefetch_end=on_prefetch_end,
                on_found=note_found,
                on_mount_start=on_mount_start,
                on_mount_end=note_mount_end,
                run=run,
            )
            if do_mount
            else (config, {})
        )
    finally:
        if do_mount:
            umount_volumes(
                config,
                resolved,
                names=names,
                mounted=apply_effective_paths(
                    config,
                    build_mount_observations(results),
                ),
                goals=_umount_goals(config, umount, found, results),
                unreached=unreached,
                on_umount_start=on_umount_start,
                on_umount_end=on_umount_end,
                run=run,
            )


def _umount_goals(
    config: Config,
    override: UmountPolicy | None,
    found: dict[VolumeSlug, FoundState],
    results: list[MountResult],
) -> UmountGoals:
    before = _states_before_nbkp(config, found)
    loops = {result.volume_slug: result.image_loops for result in results}
    return {
        slug: replace(
            plan_umount(override or volume.mount.umount, before.get(slug)),
            image_loops=loops.get(slug, ()),
        )
        for slug, volume in config.volumes.items()
        if volume.mount is not None
    }


def _states_before_nbkp(
    config: Config,
    found: dict[VolumeSlug, FoundState],
) -> dict[VolumeSlug, FoundState]:
    """
    Return how each volume was before nbkp mounted any.

    The volumes that share a disk image are found attached once it attached the first,
    and those that share an encrypted volume are found unlocked.
    """
    volumes = {slug: config.volumes[slug] for slug in found}
    images = {slug: image_location(volume) for slug, volume in volumes.items()}
    containers = {slug: container_location(volume) for slug, volume in volumes.items()}
    in_images = _as_the_first_was(found, images, found_with_image)
    return _as_the_first_was(in_images, containers, found_with_container)


def _as_the_first_was[L](
    found: dict[VolumeSlug, FoundState],
    shared: Mapping[VolumeSlug, L | None],
    combine: Callable[[FoundState, FoundState], FoundState],
) -> dict[VolumeSlug, FoundState]:
    """Correct the state of each volume by that of the first one in the same place."""
    # In the order they were found, and the first one tells how the place was.
    first = {shared[slug]: found[slug] for slug in reversed(found)}
    return {
        slug: combine(state, first[place])
        if (place := shared[slug]) is not None
        else state
        for slug, state in found.items()
    }


def _mount_phase(
    config: Config,
    resolved: ResolvedEndpoints,
    passphrase_fn: CredentialFn,
    *,
    names: list[VolumeSlug] | None,
    on_prefetch_start: Callable[[CredentialId], None] | None,
    on_prefetch_end: Callable[[CredentialId, CredentialPrefetch], None] | None,
    on_found: Callable[[VolumeSlug, FoundState], None],
    on_mount_start: Callable[[VolumeSlug], None] | None,
    on_mount_end: Callable[[VolumeSlug, MountResult], None] | None,
    run: VolumeCommandRunner,
) -> tuple[Config, dict[VolumeSlug, MountObservation]]:
    mount_results = mount_phase(
        config,
        resolved,
        passphrase_fn=passphrase_fn,
        names=names,
        on_prefetch_start=on_prefetch_start,
        on_prefetch_end=on_prefetch_end,
        on_found=on_found,
        on_mount_start=on_mount_start,
        on_mount_end=on_mount_end,
        run=run,
    )
    observations = build_mount_observations(mount_results)
    return apply_effective_paths(config, observations), observations


def mount_phase(
    config: Config,
    resolved: ResolvedEndpoints,
    *,
    passphrase_fn: CredentialFn,
    run: VolumeCommandRunner = run_on_volume,
    names: list[VolumeSlug] | None = None,
    on_prefetch_start: Callable[[CredentialId], None] | None = None,
    on_prefetch_end: Callable[[CredentialId, CredentialPrefetch], None] | None = None,
    on_found: Callable[[VolumeSlug, FoundState], None] | None = None,
    on_mount_start: Callable[[VolumeSlug], None] | None = None,
    on_mount_end: Callable[[VolumeSlug, MountResult], None] | None = None,
) -> list[MountResult]:
    """
    Retrieve every passphrase, then unlock and mount the mount-managed volumes.

    Only *names*, when given; the commands run through *run*.

    The mount half of :func:`managed_mount`, for callers that umount on their
    own terms (``disks mount`` never does). It does not umount what it
    mounted when it is interrupted: a caller that needs that wraps it in a
    ``try``/``finally``, as :func:`managed_mount` does.
    """
    # Every configured passphrase, not only those *names* selects, so one
    # approval pass covers every drive.
    # See "Why prefetch every passphrase" in docs/internals.md.
    prefetch_credentials(
        config,
        passphrase_fn,
        on_prefetch_start=on_prefetch_start,
        on_prefetch_end=on_prefetch_end,
    )
    return mount_volumes(
        config,
        resolved,
        passphrase_fn,
        names=names,
        on_found=on_found,
        on_mount_start=on_mount_start,
        on_mount_end=on_mount_end,
        run=run,
    )
