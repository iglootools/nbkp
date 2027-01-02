"""
Preflight checks with a progress bar, shared by every command that runs them.

``preflight check|troubleshoot``, ``snapshots show|prune`` and ``run`` all
probe the config before acting on it; they share the step counting and the
per-step severity icons here.
"""

from collections.abc import Collection, Sequence
from contextlib import nullcontext
from functools import partial

from pydantic import SecretStr

from nbkp.cliwiring.progress import StepProgressBar
from nbkp.cliwiring.runtime import Runtime
from nbkp.config import (
    Config,
    CredentialId,
    CredentialProvider,
    SyncSlug,
    VolumeSlug,
)
from nbkp.credentials import CredentialFn
from nbkp.disks import MountObservation
from nbkp.lockfile import Lock
from nbkp.policy import Strictness
from nbkp.preflight import (
    PreflightErrorKind,
    PreflightResult,
    check_all_syncs,
    check_step_count,
    severity_for_errors,
)
from nbkp.preflight.output import format_problems
from nbkp.remote.endpoints import ResolvedEndpoints


def start_check_step(bar: StepProgressBar, label: str) -> None:
    """Show on *bar* that the step *label* is being checked."""
    bar.on_start(f"Checking {label}...")


def end_check_step(
    bar: StepProgressBar,
    label: str,
    errors: Sequence[PreflightErrorKind],
    strictness: Strictness,
) -> None:
    """Close a step with the icon its errors deserve under *strictness*."""
    typed_errors = list(errors)
    severity = severity_for_errors(typed_errors, strictness)
    summary = format_problems(typed_errors) if typed_errors else None
    bar.on_end(f"check {label}", severity, summary)


def asked_off_screen(
    credential_fn: CredentialFn,
    provider: CredentialProvider,
    bar: StepProgressBar,
) -> CredentialFn:
    """Return *credential_fn*, with *bar* hidden for the prompt *provider* may show."""
    if provider is not CredentialProvider.PROMPT:
        return credential_fn

    def ask(credential_id: CredentialId) -> SecretStr:
        with bar.hidden():
            return credential_fn(credential_id)

    return ask


def check_all_with_progress(
    cfg: Config,
    *,
    use_progress: bool,
    only_syncs: list[SyncSlug] | None = None,
    resolved_endpoints: ResolvedEndpoints,
    dry_run: bool = False,
    mount_observations: dict[VolumeSlug, MountObservation] | None = None,
    strictness: Strictness = Strictness.IGNORE_INACTIVE,
    exclude_locations: Collection[str] = (),
    with_services: bool = True,
    lock: Lock | None = None,
    credential_fn: CredentialFn | None = None,
    runtime: Runtime,
) -> PreflightResult:
    """
    Run every check, showing a progress step per check.

    *strictness* picks the per-step icon: errors that are fatal under the current policy
    show ``✗`` (red), errors that are non-fatal (e.g. inactive volumes under
    ``IGNORE_INACTIVE``) show ``⚠`` (orange). Without *with_services*, what syncs talk
    to outside the volumes is not checked, and without *lock*, neither is which drives
    and folders these are. *credential_fn* retrieves their credentials,
    to check that it can. The probes run through *runtime*.
    """
    total = check_step_count(
        cfg,
        resolved_endpoints=resolved_endpoints,
        only_syncs=only_syncs,
        exclude_locations=exclude_locations,
        with_services=with_services,
    )

    progress = StepProgressBar(total) if use_progress and total > 0 else nullcontext()
    with progress as bar:
        return check_all_syncs(
            cfg,
            on_check_start=None if bar is None else partial(start_check_step, bar),
            on_check_end=(
                None
                if bar is None
                else partial(end_check_step, bar, strictness=strictness)
            ),
            only_syncs=only_syncs,
            resolved_endpoints=resolved_endpoints,
            dry_run=dry_run,
            mount_observations=mount_observations,
            exclude_locations=exclude_locations,
            with_services=with_services,
            lock=lock,
            credential_fn=(
                asked_off_screen(credential_fn, cfg.credential_provider, bar)
                if bar is not None and credential_fn is not None
                else credential_fn
            ),
            platform=runtime.platform,
            run=runtime.run,
            which=runtime.which,
        )
