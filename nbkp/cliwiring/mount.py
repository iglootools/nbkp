"""
Mount and umount drives around a command, under the run lock, with progress.

The phases themselves are :func:`nbkp.disks.managed_session`'s; this module adds
the progress bars, the run lock's error message and the umount failure report.
"""

from collections.abc import Generator, Mapping
from contextlib import ExitStack, contextmanager
from dataclasses import replace
from typing import override

import typer
from rich.console import Console, Group, RenderableType
from rich.text import Text

from nbkp.cliwiring.lock import print_run_lock_error
from nbkp.cliwiring.mount_progress import LifecycleProgress, mount_display_names
from nbkp.cliwiring.output_format import OutputFormat
from nbkp.cliwiring.runtime import Runtime
from nbkp.config import Config
from nbkp.credentials import PassphraseFn, PassphrasePrefetch, build_passphrase_fn
from nbkp.disks import (
    MountedSession,
    MountObservation,
    MountObserver,
    MountResult,
    UmountResult,
    any_failed,
    managed_session,
)
from nbkp.disks.output import (
    build_mount_status_table,
    umount_failure_detail,
    umount_failure_warning,
)
from nbkp.policy import Strictness
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.runlock import RunLockError


def _format_mount_status(
    progress: LifecycleProgress,
    mount_observations: dict[str, MountObservation],
) -> RenderableType:
    """Format the post-mount status table (human output only)."""
    return build_mount_status_table(
        [
            (progress.display_names.get(slug, slug), obs)
            for slug, obs in mount_observations.items()
        ],
        strictness=progress.strictness,
    )


@contextmanager
def lifecycle_session(
    cfg: Config,
    resolved: ResolvedEndpoints,
    *,
    runtime: Runtime,
    enabled: bool,
    names: list[str] | None = None,
    strictness: Strictness = Strictness.IGNORE_INACTIVE,
    umounting: bool = True,
) -> Generator[tuple[PassphraseFn, LifecycleProgress]]:
    """
    Yield the passphrase function and progress bars for a mount lifecycle.

    The bars are shown when *enabled*, and hidden while the ``prompt`` provider asks
    for a passphrase. On exit, the bars are stopped and the cached passphrases cleared.
    """
    progress = LifecycleProgress.create(
        cfg,
        resolved,
        enabled=enabled,
        names=names,
        strictness=strictness,
        umounting=umounting,
    )

    def prompt(passphrase_id: str) -> str:
        # The prompt fires at unlock, under the live mount bar.
        with progress.hidden():
            return runtime.prompt_passphrase(passphrase_id)

    passphrase_fn, cache = build_passphrase_fn(
        cfg.credential_provider,
        cfg.credential_command,
        prompt=prompt,
        environ=runtime.environ,
        run=runtime.run_credential_command,
    )
    try:
        yield passphrase_fn, progress
    finally:
        progress.stop_all()
        cache.clear()


class MountProgressObserver(MountObserver):
    """
    Follow a mount session with the lifecycle progress bars.

    Once mounted, it also prints the mount status table when *show_status* is set
    (human output).
    """

    def __init__(self, progress: LifecycleProgress, *, show_status: bool) -> None:
        """Draw on *progress*'s bars."""
        self.progress = progress
        self._show_status = show_status

    @override
    def on_prefetch_start(self, passphrase_id: str) -> None:
        """Show the credential being loaded."""
        self.progress.on_prefetch_start(passphrase_id)

    @override
    def on_prefetch_end(self, passphrase_id: str, result: PassphrasePrefetch) -> None:
        """Record the credential load's outcome."""
        self.progress.on_prefetch_end(passphrase_id, result)

    @override
    def on_mount_start(self, slug: str) -> None:
        """Show the volume being mounted."""
        self.progress.on_mount_start(slug)

    @override
    def on_mount_end(self, slug: str, result: MountResult) -> None:
        """Record the mount's outcome."""
        self.progress.on_mount_end(slug, result)

    @override
    def on_mounted(
        self,
        config: Config,
        observations: Mapping[str, MountObservation],
    ) -> None:
        """Stop the mount bars, then print the mount status table."""
        self.progress.stop_mounting()
        if self._show_status and observations:
            Console().print(_format_mount_status(self.progress, dict(observations)))

    @override
    def on_umount_start(self, slug: str) -> None:
        """Show the volume being unmounted."""
        self.progress.on_umount_start(slug)

    @override
    def on_umount_end(self, slug: str, result: UmountResult) -> None:
        """Record the umount's outcome."""
        self.progress.on_umount_end(slug, result)


def hiding_progress(runtime: Runtime, progress: LifecycleProgress) -> Runtime:
    """
    Return *runtime* with its passphrase prompt taking the bars off screen.

    The ``prompt`` provider asks at unlock, under the live mount bar.
    """

    def prompt(passphrase_id: str) -> str:
        with progress.hidden():
            return runtime.prompt_passphrase(passphrase_id)

    return replace(runtime, prompt_passphrase=prompt)


@contextmanager
def managed_session_or_exit(
    cfg: Config,
    resolved: ResolvedEndpoints,
    observer: MountProgressObserver,
    *,
    runtime: Runtime,
    writes: bool,
    mount: bool,
    umount: bool,
    output_format: OutputFormat,
) -> Generator[MountedSession]:
    """
    Run :func:`disks.managed_session` for a command, exiting 1 when the lock is held.

    The bars are stopped however the block ends, and the passphrase prompt hides them.
    """
    with ExitStack() as stack:
        stack.callback(observer.progress.stop_all)
        session = managed_session(
            cfg,
            resolved,
            hiding_progress(runtime, observer.progress),
            observer,
            writes=writes,
            mount=mount,
            umount=umount,
        )
        try:
            mounted = stack.enter_context(session)
        except RunLockError as e:
            print_run_lock_error(e, output_format, only_mounting=not writes)
            raise typer.Exit(1) from None
        yield mounted


@contextmanager
def managed_mount_or_exit(
    cfg: Config,
    resolved: ResolvedEndpoints,
    *,
    runtime: Runtime,
    writes: bool,
    mount: bool = True,
    umount: bool = True,
    output_format: OutputFormat = OutputFormat.HUMAN,
    strictness: Strictness = Strictness.IGNORE_INACTIVE,
    umount_results: list[UmountResult] | None = None,
) -> Generator[tuple[Config, dict[str, MountObservation]]]:
    """
    Wrap :func:`disks.managed_session` for a command that checks or prunes.

    Adds the progress bars, the run lock's error message and the umount report.

    Yields ``(resolved_config, mount_observations)``. ``resolved_config`` is *cfg*
    with discovered mountpoints filled in for mount-managed volumes that omitted
    ``path``. Observations capture the runtime state discovered during mount so
    that preflight checks can reuse it instead of re-probing.

    Parameters
    ----------
    cfg:
        The loaded config.
    resolved:
        The SSH endpoint resolution chose for each remote volume.
    runtime:
        Runs the udisks commands and the probes on the volumes' hosts, and
        supplies the credential providers' environment and command runner,
        and the run lock.
    writes:
        Whether the block modifies a destination (a prune). The run lock is
        held from before the first mount to after the last umount when the
        block writes, or mounts a drive; when another command holds it, the
        command exits 1 before mounting anything.
    mount:
        When ``False`` (or no volumes have mount config), mounting and
        umounting are both skipped.
    umount:
        When ``False``, the umount phase is skipped even if volumes
        were mounted.
    output_format:
        Controls whether Rich spinner / result lines are printed.
    strictness:
        Picks the per-mount severity icon when the operation fails.
        See :func:`nbkp.disks.mount_result_severity`.

    umount_results:
        When given, the umount results are appended to it once the block
        exits, and the caller reports them. Otherwise a failed umount (a
        drive possibly left mounted or unlocked) is reported on stderr and
        fails a command that would have succeeded (exit 1). When the block
        raises, the failures are reported on stderr either way.

    """
    observer = MountProgressObserver(
        LifecycleProgress.create(
            cfg,
            resolved,
            enabled=output_format is OutputFormat.HUMAN,
            strictness=strictness,
        ),
        show_status=output_format is OutputFormat.HUMAN,
    )
    session: MountedSession | None = None
    try:
        with managed_session_or_exit(
            cfg,
            resolved,
            observer,
            runtime=runtime,
            writes=writes,
            mount=mount,
            umount=umount,
            output_format=output_format,
        ) as session:
            yield session.config, dict(session.observations)
    except BaseException:
        # The body failed (or was interrupted) and exits with its own error,
        # but a drive left mounted or unlocked must still be reported: with
        # -o json no progress line has shown it.
        if session is not None:
            if umount_results is not None:
                umount_results.extend(session.umount_results)
            print_umount_failures(session.umount_results, mount_display_names(cfg))
        raise
    if umount_results is not None:
        umount_results.extend(session.umount_results)
    else:
        _exit_on_umount_failure(session.umount_results, mount_display_names(cfg))


def print_umount_failures(
    results: list[UmountResult],
    display_names: dict[str, str],
) -> None:
    """
    Print the umount failures to stderr.

    Printed to stderr in every output format, since stdout already holds the command's
    report.
    """
    if any_failed(results):
        Console(stderr=True).print(format_umount_failures(results, display_names))


def _exit_on_umount_failure(
    results: list[UmountResult],
    display_names: dict[str, str],
) -> None:
    """Fail a completed command when a volume stayed mounted or unlocked."""
    print_umount_failures(results, display_names)
    if any_failed(results):
        raise typer.Exit(1)


def format_umount_failures(
    results: list[UmountResult],
    display_names: dict[str, str],
) -> Group:
    """One line per volume that could not be unmounted or locked, for stderr."""
    return Group(
        *(
            Text.assemble(
                ("Umount failed: ", "bold red"),
                f"{display_names.get(r.volume_slug, r.volume_slug)}: ",
                umount_failure_detail(r) or "",
                f" ({umount_failure_warning(r)})",
            )
            for r in results
            if not r.success
        ),
    )
