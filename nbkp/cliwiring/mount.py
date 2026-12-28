"""
Mount and umount drives around a command, under the run lock, with progress.

The phases themselves are :func:`nbkp.disks.managed_session`'s; this module adds
the progress bars, the run lock's error message and the umount failure report.
"""

from collections.abc import Callable, Generator, Mapping
from contextlib import AbstractContextManager, ExitStack, contextmanager
from dataclasses import replace
from typing import override

import typer
from pydantic import SecretStr
from rich.console import Console, Group, RenderableType
from rich.text import Text

from nbkp.cliwiring.errors import exit_on_error
from nbkp.cliwiring.mount_progress import LifecycleProgress, mount_display_names
from nbkp.cliwiring.output_format import OutputFormat
from nbkp.cliwiring.runtime import Runtime
from nbkp.config import Config, CredentialId, UmountPolicy, VolumeSlug
from nbkp.credentials import CredentialFn, CredentialPrefetch, build_credential_fn
from nbkp.disks import (
    MountedSession,
    MountObservation,
    MountObserver,
    MountResult,
    UmountResult,
    any_umount_fatal,
    managed_session,
    umount_result_severity,
)
from nbkp.disks.output import (
    build_mount_status_table,
    umount_failure_detail,
    umount_failure_warning,
)
from nbkp.policy import Severity, Strictness
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.runlock import RunLockError
from nbkp.theme import severity_style


def _format_mount_status(
    progress: LifecycleProgress,
    mount_observations: dict[VolumeSlug, MountObservation],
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
    names: list[VolumeSlug] | None = None,
    strictness: Strictness = Strictness.IGNORE_INACTIVE,
    umounting: bool = True,
) -> Generator[tuple[CredentialFn, LifecycleProgress]]:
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

    def prompt(passphrase_id: CredentialId) -> SecretStr:
        # The prompt fires at unlock, under the live mount bar.
        with progress.hidden():
            return runtime.prompt_credential(passphrase_id)

    passphrase_fn, cache = build_credential_fn(
        cfg.credential_provider,
        cfg.credential_command,
        prompt=prompt,
        environ=runtime.environ,
        run=runtime.run_credential_command,
        fallbacks=cfg.secret_fallbacks(),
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
    def on_prefetch_start(self, passphrase_id: CredentialId) -> None:
        """Show the credential being loaded."""
        self.progress.on_prefetch_start(passphrase_id)

    @override
    def on_prefetch_end(
        self,
        passphrase_id: CredentialId,
        result: CredentialPrefetch,
    ) -> None:
        """Record the credential load's outcome."""
        self.progress.on_prefetch_end(passphrase_id, result)

    @override
    def on_mount_start(self, slug: VolumeSlug) -> None:
        """Show the volume being mounted."""
        self.progress.on_mount_start(slug)

    @override
    def on_mount_end(self, slug: VolumeSlug, result: MountResult) -> None:
        """Record the mount's outcome."""
        self.progress.on_mount_end(slug, result)

    @override
    def on_mounted(
        self,
        config: Config,
        observations: Mapping[VolumeSlug, MountObservation],
    ) -> None:
        """Stop the mount bars, then print the mount status table."""
        self.progress.stop_mounting()
        if self._show_status and observations:
            Console().print(_format_mount_status(self.progress, dict(observations)))

    @override
    def on_umount_start(self, slug: VolumeSlug) -> None:
        """Show the volume being unmounted."""
        self.progress.on_umount_start(slug)

    @override
    def on_umount_end(self, slug: VolumeSlug, result: UmountResult) -> None:
        """Record the umount's outcome."""
        self.progress.on_umount_end(slug, result)


def hiding_progress(
    runtime: Runtime,
    hidden: Callable[[], AbstractContextManager[None]],
) -> Runtime:
    """
    Return *runtime* with its credential prompt taking the progress off screen.

    *hidden* does, for the block. The ``prompt`` provider asks at unlock, under the live
    mount bar, or before a command sync runs, under the run's spinner.
    """

    def prompt(passphrase_id: CredentialId) -> SecretStr:
        with hidden():
            return runtime.prompt_credential(passphrase_id)

    return replace(runtime, prompt_credential=prompt)


@contextmanager
def managed_session_or_exit(
    cfg: Config,
    resolved: ResolvedEndpoints,
    observer: MountProgressObserver,
    *,
    runtime: Runtime,
    writes: bool,
    mount: bool,
    umount: UmountPolicy | None,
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
            hiding_progress(runtime, observer.progress.hidden),
            observer,
            writes=writes,
            mount=mount,
            umount=umount,
        )
        try:
            mounted = stack.enter_context(session)
        except RunLockError as e:
            exit_on_error(e, output_format, only_mounting=not writes)
        yield mounted


@contextmanager
def managed_mount_or_exit(
    cfg: Config,
    resolved: ResolvedEndpoints,
    *,
    runtime: Runtime,
    writes: bool,
    mount: bool = True,
    umount: UmountPolicy | None = None,
    output_format: OutputFormat = OutputFormat.HUMAN,
    strictness: Strictness = Strictness.IGNORE_INACTIVE,
) -> Generator[MountedSession]:
    """
    Wrap :func:`disks.managed_session` for a command that checks or prunes.

    Adds the progress bars, the run lock's error message and the umount report.

    Yields the session: its config, to use instead of *cfg*, has the discovered
    mountpoints filled in for the mount-managed volumes that omitted ``path``, and its
    observations let preflight reuse what mounting found instead of re-probing.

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
        The umount policy of every volume, instead of the one in its config.
    output_format:
        Controls whether Rich spinner / result lines are printed.
    strictness:
        Decides whether a drive that is absent, or on a host out of reach, is a
        failure. See :func:`nbkp.disks.mount_result_severity` and
        :func:`nbkp.disks.umount_result_severity`.

    A failed umount (a drive possibly left mounted or unlocked) is reported
    on stderr. It fails a command that would have succeeded (exit 1); when
    the block raises, it is reported and the block's error goes on. A host out
    of reach only fails it under ``Strictness.IGNORE_NONE``.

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
            yield session
    except BaseException:
        # The body failed (or was interrupted) and exits with its own error,
        # but a drive left mounted or unlocked must still be reported: with
        # -o json no progress line has shown it.
        if session is not None:
            print_umount_failures(
                session.umount_results,
                mount_display_names(cfg),
                strictness,
            )
        raise
    print_umount_failures(session.umount_results, mount_display_names(cfg), strictness)
    if any_umount_fatal(session.umount_results, strictness):
        raise typer.Exit(1)


def print_umount_failures(
    results: list[UmountResult],
    display_names: dict[VolumeSlug, str],
    strictness: Strictness,
) -> None:
    """
    Print the umount failures to stderr.

    Printed to stderr in every output format, since stdout already holds the command's
    report.
    """
    lines = format_umount_failures(results, display_names, strictness)
    if lines.renderables:
        Console(stderr=True).print(lines)


def format_umount_failures(
    results: list[UmountResult],
    display_names: dict[VolumeSlug, str],
    strictness: Strictness,
) -> Group:
    """
    One line per volume that could not be unmounted or locked, for stderr.

    A warning too, when a drive may be left mounted. One about a host that never
    answered has nothing to add to what mounting said.
    """
    return Group(
        *(
            _umount_failure_line(r, display_names, severity)
            for r in results
            if (severity := umount_result_severity(r, strictness)) is Severity.ERROR
            or umount_failure_warning(r) is not None
        ),
    )


def _umount_failure_line(
    result: UmountResult,
    display_names: dict[VolumeSlug, str],
    severity: Severity,
) -> Text:
    warning = umount_failure_warning(result)
    return Text.assemble(
        ("Umount failed: ", f"bold {severity_style(severity)}"),
        f"{display_names.get(result.volume_slug, result.volume_slug)}: ",
        umount_failure_detail(result) or "",
        f" ({warning})" if warning is not None else "",
    )
