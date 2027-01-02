"""The ``nbkp-demo output`` command: every human output rendered with fake data."""

import contextlib
import tempfile
from dataclasses import replace
from io import StringIO
from pathlib import Path

import typer
import yaml
from rich.console import Console, Group, RenderableType
from rich.panel import Panel
from rich.text import Text

from nbkp.backup.output.pipeline import abort_message, build_results_panel
from nbkp.backup.output.snapshots import format_human_prune_results
from nbkp.backup.pipeline import PipelineResult
from nbkp.cliwiring.invocation import Invocation
from nbkp.cliwiring.runtime import Runtime, runtime_of
from nbkp.config import (
    DISKS_FILE,
    ConfigError,
    SyncEndpointSlug,
    SyncsFile,
    SyncSlug,
    VolumeSlug,
    load_config,
)
from nbkp.config.output import format_config_error, format_human_config
from nbkp.ordering.output import (
    build_mermaid_graph,
    format_mermaid_ascii_graph,
    format_rich_tree_graph,
)
from nbkp.policy import Strictness
from nbkp.preflight import (
    BetaEngineWarning,
    InPlaceSnapshotsSuggestion,
    StrongerEngineSuggestion,
    collect_issues,
    gather_remediation_facts,
)
from nbkp.preflight.output import (
    TroubleshootContext,
    format_human_check,
    format_human_troubleshoot,
)
from nbkp.preflight.output.warnings import format_warnings
from nbkp.remote.resolution import resolve_all_endpoints
from nbkp.sync import SyncOutcome
lazy from nbkp.backup.testkit.results import prune_dry_run_results, prune_results
lazy from nbkp.config.testkit import config_show_config
lazy from nbkp.preflight.testkit import (
    check_config,
    check_data,
    troubleshoot_config,
    troubleshoot_data,
)
lazy from nbkp.sync.testkit.results import dry_run_results, run_results

_console = Console()


def _print_sample(
    title: str,
    renderable: RenderableType,
    *,
    markup: bool = True,
) -> None:
    """Render *renderable* in a panel titled after the function that built it."""
    buf = StringIO()
    Console(file=buf, force_terminal=True, width=_console.width - 4).print(
        renderable,
        highlight=markup,
        markup=markup,
    )
    _console.print(
        Panel(
            Text.from_ansi(buf.getvalue().rstrip("\n")),
            title=f"[bold]{title}[/bold]",
            border_style="cyan",
            padding=(0, 1),
        ),
    )


def output_cmd(ctx: typer.Context) -> None:
    """Render all human output functions with fake data."""
    _print_config_show()
    _print_config_graph()
    _print_check()
    _print_run()
    _print_prune()
    _print_troubleshoot(runtime_of(ctx))
    _print_config_errors()


def _print_config_show() -> None:
    config = config_show_config()
    resolved = resolve_all_endpoints(config)
    _print_sample(
        "format_human_config",
        format_human_config(config, resolved_endpoints=resolved),
    )


def _print_config_graph() -> None:
    config = config_show_config()
    _print_sample("format_rich_tree_graph", format_rich_tree_graph(config))
    _print_sample("format_mermaid_ascii_graph", format_mermaid_ascii_graph(config))
    _print_sample(
        "build_mermaid_graph (mermaid syntax)",
        build_mermaid_graph(config),
        markup=False,
    )


def _print_check() -> None:
    config = check_config()
    preflight = check_data(config)
    _print_sample(
        "format_human_check",
        format_human_check(
            preflight.ssh_endpoint_statuses,
            preflight.volume_statuses,
            preflight.sync_statuses,
            config,
            resolved_endpoints=resolve_all_endpoints(config),
            wrap_in_panel=False,
            invocation=Invocation(),
            suggestions=[
                InPlaceSnapshotsSuggestion(
                    volume=VolumeSlug("laptop"),
                    filesystem="btrfs",
                    engines=("btrfs", "reflink"),
                    endpoints=(SyncEndpointSlug("laptop-photos"),),
                ),
                StrongerEngineSuggestion(
                    volume=VolumeSlug("usb-drive"),
                    filesystem="btrfs",
                    engine="hard-link",
                    stronger="btrfs",
                    in_place=False,
                    endpoints=(SyncEndpointSlug("usb-music"),),
                ),
            ],
        ),
    )
    _print_sample(
        "format_warnings",
        Group(
            *format_warnings(
                [
                    BetaEngineWarning(
                        engine="borg",
                        minimum_version="2.0.0b25",
                        syncs=(SyncSlug("photos-to-borg"),),
                    ),
                ],
            ),
        ),
    )


def _print_run() -> None:
    """Show ``nbkp run``'s output: its results panel, real and dry, and its abort."""
    config = check_config()
    preflight = check_data(config)
    resolved = resolve_all_endpoints(config)
    for results, dry_run in (
        (run_results(config), False),
        (dry_run_results(config), True),
    ):
        pipeline = PipelineResult(
            preflight=preflight,
            results=results,
            has_preflight_errors=False,
            has_sync_failures=any(r.outcome is SyncOutcome.FAILED for r in results),
        )
        _print_sample(
            f"build_results_panel ({'--dry-run' if dry_run else 'run'})",
            build_results_panel(
                pipeline,
                config,
                resolved,
                Strictness.IGNORE_INACTIVE,
                dry_run=dry_run,
            ),
        )
    aborted = PipelineResult(
        preflight=preflight,
        results=[],
        has_preflight_errors=True,
        has_sync_failures=False,
    )
    _print_sample(
        "abort_message",
        abort_message(
            aborted,
            Strictness.IGNORE_NONE,
            "nbkp preflight troubleshoot -S ignore-none",
        ),
    )


def _print_prune() -> None:
    config = config_show_config()
    _print_sample(
        "format_human_prune_results (prune)",
        format_human_prune_results(prune_results(config), dry_run=False),
    )
    _print_sample(
        "format_human_prune_results (--dry-run)",
        format_human_prune_results(prune_dry_run_results(config), dry_run=True),
    )


def _print_troubleshoot(runtime: Runtime) -> None:
    config = troubleshoot_config()
    preflight = troubleshoot_data(config)
    issues = collect_issues(
        preflight.ssh_endpoint_statuses,
        preflight.volume_statuses,
        preflight.sync_statuses,
    )
    ctx = TroubleshootContext(
        identity=preflight.identity,
        config=config,
        invocation=Invocation(),
        resolved_endpoints=resolve_all_endpoints(config),
    )
    facts = gather_remediation_facts(
        issues,
        config,
        ctx.resolved_endpoints,
        run=runtime.run,
    )
    _print_sample(
        "format_human_troubleshoot",
        format_human_troubleshoot(issues, replace(ctx, facts=facts)),
    )


class _DemoConfigLoadsError(AssertionError):
    """A demo config meant to fail loading loaded."""

    def __init__(self, text: str | None) -> None:
        super().__init__(f"demo config unexpectedly loads: {text!r}")
        self.text = text


def _load_error(name: str, text: str | None) -> ConfigError:
    """
    Return the ConfigError ``load_config`` raises for a ``disks.yaml`` holding *text*.

    A missing file when *text* is ``None``.

    Raises when the file unexpectedly loads: the panel would otherwise
    render empty and the demo would silently stop showing that error.
    """
    directory = Path(name)
    if text is not None:
        directory.mkdir()
        (directory / DISKS_FILE).write_text(text, encoding="utf-8")
    try:
        load_config(directory, syncs=SyncsFile.IGNORED)
    except ConfigError as e:
        return e
    raise _DemoConfigLoadsError(text)


def _print_config_errors() -> None:
    invalid_configs: list[tuple[str, str | None]] = [
        ("file not found", None),
        ("invalid YAML", "not_a_list:\n  - [invalid"),
        (
            "invalid volume type",
            yaml.safe_dump({"volumes": {"v": {"type": "ftp", "path": "/x"}}}),
        ),
        (
            "unknown server reference",
            yaml.safe_dump(
                {
                    "ssh-endpoints": {},
                    "volumes": {
                        "v": {
                            "type": "remote",
                            "ssh-endpoint": "missing",
                            "path": "/x",
                        },
                    },
                },
            ),
        ),
        (
            "missing required field",
            yaml.safe_dump({"volumes": {"v": {"type": "local"}}}),
        ),
    ]
    # Relative paths, from a scratch directory, keep the messages short.
    with (
        tempfile.TemporaryDirectory(prefix="nbkp-demo-") as config_dir,
        contextlib.chdir(config_dir),
    ):
        for title, text in invalid_configs:
            error = _load_error(title.lower().replace(" ", "-"), text)
            _print_sample(f"format_config_error ({title})", format_config_error(error))
