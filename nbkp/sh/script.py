"""
Generate a standalone bash script from nbkp config.

Compiles a Config into a self-contained shell script that performs
the same sync operations as ``nbkp run``, with all paths and
options baked in.  The generated script accepts ``--dry-run``,
``--progress``, ``--strictness`` and ``--help`` flags at runtime, and exits
with the codes of ``nbkp run`` (2 on a usage error).
"""

import importlib.resources
import os
import textwrap
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum, auto
from pathlib import Path
from typing import get_args

lazy from jinja2 import Environment, Template

from nbkp.config import (
    Config,
    LocalVolume,
    RemoteVolume,
    RsyncSyncConfig,
    SnapshotEngine,
    SyncConfig,
    sync_predecessors,
)
from nbkp.ordering.graph import sort_syncs
from nbkp.remote.endpoints import ResolvedEndpoints, location_excluded
from nbkp.runlock import RUN_LOCK_STATE_SUBPATH
from nbkp.sh.commands import INACTIVE
from nbkp.sh.preflight import build_preflight_block
from nbkp.sh.quoting import (
    SCRIPT_DIR,
    comment_out,
    comment_text,
    has_shell_var,
    quote,
)
from nbkp.sh.spec import build_sync_spec
from nbkp.sh.steps import Step, build_steps
from nbkp.snapshotengine.engines import describe


class UnsupportedEngineError(ValueError):
    """
    An enabled sync has an engine that generated scripts do not support yet.

    Leaving it out would give a script that does less than ``nbkp run`` without saying
    so, so none is generated.
    """

    def __init__(self, sync_slug: str, sync_type: str) -> None:
        """Build the error for the sync named *sync_slug*, of type *sync_type*."""
        self.sync_slug = sync_slug
        self.sync_type = sync_type
        super().__init__(f"sync '{sync_slug}' has type '{sync_type}'")


class VolumeWithoutPathError(ValueError):
    """
    A volume an enabled sync of the script uses has no ``path``.

    The script is static, so it cannot discover a mount-managed volume's
    mountpoint at run time (mount management is left out of ``sh``).
    """

    def __init__(self, volume_slug: str) -> None:
        """Build the error for the volume named *volume_slug*."""
        self.volume_slug = volume_slug
        super().__init__(
            f"volume '{volume_slug}': 'path' is required for shell script generation",
        )


@dataclass(frozen=True, kw_only=True)
class ScriptOptions:
    """
    Options for generating a script.

    ``platform`` (a ``sys.platform`` value) selects the snapshot timestamp format and
    how a local volume's filesystem type is read; it is supplied by the CLI so
    generation stays deterministic.
    """

    platform: str
    config_path: str | Path | None = None
    output_file: str | Path | None = None
    relative_src: bool = False
    relative_dst: bool = False
    portable: bool = True


def generate_script(
    config: Config,
    options: ScriptOptions,
    *,
    now: datetime,
    resolved_endpoints: ResolvedEndpoints,
) -> str:
    """
    *now* is the generation time written to the header.

    Raises :class:`VolumeWithoutPathError` when a volume an enabled sync uses
    has no ``path``, and :class:`UnsupportedEngineError` when one has an
    engine other than rsync.
    """
    resolved = resolved_endpoints
    vol_paths = _build_vol_paths(config, options)
    ctx = _build_script_context(config, options, vol_paths, now, resolved)
    return _load_template().render(ctx) + "\n"


class _StubKind(StrEnum):
    """Why a sync's body is not rendered."""

    LOCATION_EXCLUDED = auto()
    """A volume's SSH endpoints are all at an excluded location."""
    NO_PATH = auto()
    """A disabled sync's volume has no path."""
    ENGINE = auto()
    """A disabled sync has an engine that scripts do not support."""


def _stub_reason(kind: _StubKind, volumes: list[str]) -> str:
    """Word why the body of a sync using *volumes* is not rendered, for the script."""
    match kind:
        case _StubKind.LOCATION_EXCLUDED:
            return (
                f"volume {', '.join(volumes)}: all SSH endpoints at an excluded"
                " location (applied when the script was generated)"
            )
        case _StubKind.NO_PATH:
            return f"volume {', '.join(volumes)} has no 'path'"
        case _StubKind.ENGINE:
            return "generated scripts do not support its type"


@dataclass(frozen=True)
class _SyncContext:
    slug: str
    fn_name: str  # noqa: DC06 -- read by templates/backup.sh.j2
    enabled: bool
    preflight: str
    steps: tuple[Step, ...]
    predecessors: tuple[str, ...]
    # Set when the sync's body cannot be rendered: a volume left out by
    # endpoint resolution for its location (the sync is then inactive, and
    # only a preflight that says so is rendered), or, for a disabled sync, a
    # volume without a path. A comment-safe text.
    stub_reason: str | None = None  # noqa: DC06 -- read by templates/backup.sh.j2


def _load_template() -> Template:
    """Load the Jinja2 template with shell-friendly delimiters."""
    tpl_text = (
        importlib.resources.files("nbkp.sh.templates")
        .joinpath("backup.sh.j2")
        .read_text(encoding="utf-8")
    )
    env = Environment(  # noqa: S701 -- a shell script, not HTML; values are shell-quoted
        variable_start_string="${{",
        variable_end_string="}}",
        block_start_string="<%",
        block_end_string="%>",
        comment_start_string="<#",
        comment_end_string="#>",
        trim_blocks=True,
        lstrip_blocks=True,
        keep_trailing_newline=True,
    )
    env.filters["comment_out"] = comment_out
    return env.from_string(tpl_text)


def _build_vol_paths(config: Config, options: ScriptOptions) -> dict[str, str]:
    """
    Map each volume that has a ``path`` to the path baked into the script.

    A volume without one is left out: only an enabled sync using it is an
    error, raised when that sync is rendered.
    """
    syncs = config.syncs.values()
    src_slugs = {
        ep.volume for s in syncs if (ep := config.source_endpoint(s)) is not None
    }
    dst_slugs = {
        ep.volume for s in syncs if (ep := config.destination_endpoint(s)) is not None
    }
    return {
        slug: _resolve_vol_path(
            slug,
            vol,
            vol.path,
            options,
            src_slugs=src_slugs,
            dst_slugs=dst_slugs,
        )
        for slug, vol in config.volumes.items()
        if vol.path is not None
    }


def _resolve_vol_path(
    slug: str,
    vol: LocalVolume | RemoteVolume,
    path: str,
    options: ScriptOptions,
    *,
    src_slugs: set[str],
    dst_slugs: set[str],
) -> str:
    match vol:
        case RemoteVolume():
            return path
        case LocalVolume():
            should_relativize = (slug in src_slugs and options.relative_src) or (
                slug in dst_slugs and options.relative_dst
            )
            if should_relativize and options.output_file is not None:
                output_dir = Path(options.output_file).parent
                return f"{SCRIPT_DIR}/{os.path.relpath(path, output_dir)}"
            else:
                return path


def _slug_to_fn(slug: str) -> str:
    return f"sync_{slug.replace('-', '_')}"


def _build_sync_context(
    slug: str,
    config: Config,
    vol_paths: dict[str, str],
    resolved_endpoints: ResolvedEndpoints,
    platform: str,
    *,
    predecessors: set[str],
) -> _SyncContext:
    """
    Disabled syncs are rendered too: the template emits them commented out.

    A sync with a location-excluded volume is inactive, as ``nbkp run``
    reports it: its preflight returns ``INACTIVE`` and no sync body is
    rendered, since no endpoint was resolved to reach the volume. A disabled
    sync with a volume without a path is left as a comment; an enabled one
    raises :class:`VolumeWithoutPathError`. So it goes for a sync of another engine:
    a comment when disabled, :class:`UnsupportedEngineError` when enabled.
    """
    sync = config.syncs[slug]
    if not isinstance(sync, RsyncSyncConfig):
        if sync.enabled:
            raise UnsupportedEngineError(slug, sync.type)
        reason = _stub_reason(_StubKind.ENGINE, [])
        return _stub_context(slug, sync, predecessors, reason, preflight="")
    volumes = _sync_volumes(sync, config)
    excluded = [
        v for v in volumes if location_excluded(config.volumes[v], resolved_endpoints)
    ]
    without_path = [v for v in volumes if v not in vol_paths]
    if excluded:
        reason = _stub_reason(_StubKind.LOCATION_EXCLUDED, excluded)
        return _stub_context(
            slug,
            sync,
            predecessors,
            reason,
            preflight=f"nbkp_log {quote(f'INACTIVE: {reason}')}\nreturn {INACTIVE}",
        )
    if without_path and sync.enabled:
        raise VolumeWithoutPathError(without_path[0])
    if without_path:
        reason = _stub_reason(_StubKind.NO_PATH, without_path)
        return _stub_context(slug, sync, predecessors, reason, preflight="")
    spec = build_sync_spec(sync, config, vol_paths, resolved_endpoints, platform)
    return _SyncContext(
        slug=slug,
        fn_name=_slug_to_fn(slug),
        enabled=spec.sync.enabled,
        preflight=build_preflight_block(spec),
        steps=build_steps(spec),
        predecessors=tuple(_slug_to_fn(p) for p in sorted(predecessors)),
    )


def _stub_context(
    slug: str,
    sync: SyncConfig,
    predecessors: set[str],
    reason: str,
    *,
    preflight: str,
) -> _SyncContext:
    return _SyncContext(
        slug=slug,
        fn_name=_slug_to_fn(slug),
        enabled=sync.enabled,
        preflight=preflight,
        steps=(),
        predecessors=tuple(_slug_to_fn(p) for p in sorted(predecessors)),
        stub_reason=comment_text(reason),
    )


def _sync_volumes(sync: SyncConfig, config: Config) -> list[str]:
    """Slugs of the volumes of the sync's endpoints, deduplicated."""
    return list(dict.fromkeys(ep.volume for ep in config.endpoints_of(sync)))


# As wide as the rest of the header.
_HEADER_WIDTH = 82


def _snapshot_engine_lines() -> list[str]:
    """Return the lines of the header that say what the script does per engine."""
    return [
        line
        for engine in get_args(SnapshotEngine)
        for line in textwrap.wrap(
            describe(engine).script_summary,
            width=_HEADER_WIDTH,
            initial_indent="#   - ",
            subsequent_indent="#     ",
            break_on_hyphens=False,
        )
    ]


def _build_script_context(
    config: Config,
    options: ScriptOptions,
    vol_paths: dict[str, str],
    now: datetime,
    resolved_endpoints: ResolvedEndpoints,
) -> dict[str, object]:
    pred_map = sync_predecessors(config.syncs)
    syncs = [
        _build_sync_context(
            slug,
            config,
            vol_paths,
            resolved_endpoints,
            options.platform,
            predecessors=pred_map.get(slug, set()),
        )
        for slug in sort_syncs(config.syncs)
    ]
    return {
        "timestamp": now.isoformat(timespec="seconds").replace("+00:00", "Z"),
        "config_line": (
            f"# Config: {comment_text(str(options.config_path or '<stdin>'))}"
        ),
        "has_remote_volume": any(
            isinstance(volume, RemoteVolume) for volume in config.volumes.values()
        ),
        "has_script_dir": any(has_shell_var(p) for p in vol_paths.values()),
        "portable": options.portable,
        # Rendered from the module nbkp's own commands lock through, so the
        # script and `nbkp run` always lock the same file.
        "run_lock_state_subpath": RUN_LOCK_STATE_SUBPATH,
        "snapshot_engine_lines": _snapshot_engine_lines(),
        "syncs": syncs,
        "enabled_syncs": [s for s in syncs if s.enabled],
    }
