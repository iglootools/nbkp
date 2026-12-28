"""
Wrap the slugs that tests and fixtures write as literals in their domain type.

    python tmp-refactoring/wrap_slugs.py nbkp/preflight/testkit tests

``config.volumes["usb"]`` becomes ``config.volumes[VolumeSlug("usb")]``. What a literal
is a slug of comes from the tables below: the name of the mapping it is looked up in, of
the keyword it is given to, or of the function and the position it has there. Imports
are added; ruff's formatter and its rules COM812 and I do the rest.
"""

import ast
import re
import sys
from collections.abc import Iterator
from pathlib import Path

_SSH, _VOLUME, _SERVICE, _ENDPOINT, _SYNC = (
    "SshEndpointSlug",
    "VolumeSlug",
    "ServiceSlug",
    "SyncEndpointSlug",
    "SyncSlug",
)

MAPPINGS = {
    "ssh_endpoints": _SSH,
    "ssh_endpoint_statuses": _SSH,
    "volumes": _VOLUME,
    "volume_statuses": _VOLUME,
    "vol_statuses": _VOLUME,
    "observations": _VOLUME,
    "obs": _VOLUME,
    "seen": _VOLUME,
    "resolved": _VOLUME,
    "resolved_endpoints": _VOLUME,
    "services": _SERVICE,
    "sync_endpoints": _ENDPOINT,
    "source_endpoint_statuses": _ENDPOINT,
    "destination_endpoint_statuses": _ENDPOINT,
    "newest_snapshots": _ENDPOINT,
    "syncs": _SYNC,
    "sync_statuses": _SYNC,
    "results_by_slug": _SYNC,
    "results": _SYNC,
    "preds": _SYNC,
}
"""The mappings by slug: their keys are wrapped in a lookup and in a literal."""

KEYWORDS = {
    "volume_slug": _VOLUME,
    "endpoint_slug": _ENDPOINT,
    "sync_slug": _SYNC,
    "only_syncs": _SYNC,
}

ARGUMENTS: dict[str, dict[int | str, str]] = {
    "SshEndpointStatus.from_diagnostics": {0: _SSH, "slug": _SSH},
    "standalone_ssh_status": {0: _SSH},
    "_assert_drop_reported": {1: _SSH},
    "DriveCheck": {0: _VOLUME},
    "MountResult": {0: _VOLUME},
    "UmountResult": {0: _VOLUME},
    "VolumePlan": {0: _VOLUME},
    "VolumeStatus": {0: _VOLUME},
    "VolumeStatus.from_diagnostics": {0: _VOLUME},
    "volume_status": {1: _VOLUME},
    "vol_status": {0: _VOLUME},
    "active_vol_status": {0: _VOLUME},
    "inactive_vol_status": {0: _VOLUME},
    "_volume_status": {0: _VOLUME},
    "progress.on_mount_start": {0: _VOLUME},
    "_plan": {"names": _VOLUME},
    "init_volumes": {"names": _VOLUME},
    "managed_mount": {"names": _VOLUME},
    "mount_phase": {"names": _VOLUME},
    "mount_volumes": {"names": _VOLUME},
    "umount_volumes": {"names": _VOLUME},
    "backup_tools_on": {1: _VOLUME},
    "active_src_ep_status": {0: _ENDPOINT},
    "active_dst_ep_status": {0: _ENDPOINT},
    "inactive_src_ep_status": {0: _ENDPOINT},
    "inactive_dst_ep_status": {0: _ENDPOINT},
    "src_ep_status": {0: _ENDPOINT},
    "dst_ep_status": {0: _ENDPOINT},
    "_snapshot_source_status": {1: _ENDPOINT},
    "SyncResult.failed": {0: _SYNC},
    "SyncResult.skipped": {0: _SYNC},
    "SyncResult.succeeded": {0: _SYNC},
    "_unmounted_volume_scenario": {0: _SYNC},
    "SyncResult": {0: _SYNC},
    "SyncResult.cancelled": {0: _SYNC, "upstream": _SYNC},
    "sync_status": {2: _SYNC},
    "rsync_sync": {1: _SYNC},
    "snapshots_path": {1: _SYNC},
    "broken_destination": {2: _SYNC},
}
"""The arguments that are slugs, by function: a position or a keyword."""

SKIPPED = {"test_credentials.py"}
"""Its ``results`` are by credential id."""


def _terminal_name(node: ast.expr) -> str | None:
    match node:
        case ast.Name(id=name) | ast.Attribute(attr=name):
            return name
        case _:
            return None


def _literals(node: ast.expr | None) -> Iterator[ast.expr]:
    match node:
        case ast.Constant(value=str()) | ast.JoinedStr():
            yield node
        case ast.List(elts=items) | ast.Tuple(elts=items):
            for item in items:
                yield from _literals(item)
        case _:
            pass


def _keys(node: ast.expr) -> Iterator[ast.expr]:
    if isinstance(node, ast.Dict):
        for key in node.keys:
            yield from _literals(key)


def _slugs_of_call(call: ast.Call) -> Iterator[tuple[ast.expr, str]]:
    # The sections of a Config take plain keys: pydantic converts them.
    called = ast.unparse(call.func)
    slugs = ARGUMENTS.get(called, {})
    given: list[tuple[int | str | None, ast.expr]] = [
        *enumerate(call.args),
        *((keyword.arg, keyword.value) for keyword in call.keywords),
    ]
    for where, value in given:
        slug = slugs.get(where) if where is not None else None
        if slug is None and isinstance(where, str):
            slug = KEYWORDS.get(where)
        if slug is not None:
            yield from ((literal, slug) for literal in _literals(value))
        if isinstance(where, str) and where in MAPPINGS and called != "Config":
            yield from ((key, MAPPINGS[where]) for key in _keys(value))


def _slugs_in(tree: ast.Module) -> Iterator[tuple[ast.expr, str]]:
    for node in ast.walk(tree):
        match node:
            case ast.Subscript(value=mapping, slice=key):
                slug = MAPPINGS.get(_terminal_name(mapping) or "")
                if slug is not None:
                    yield from ((literal, slug) for literal in _literals(key))
            case ast.Call():
                yield from _slugs_of_call(node)
            case _:
                pass


def _with_import(source: str, names: set[str]) -> str:
    imported = {
        alias.name
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
    }
    missing = sorted(names - imported)
    first = re.search(r"^(lazy )?(import|from) ", source, re.MULTILINE)
    if not missing or first is None:
        return source
    line = f"from nbkp.config import {', '.join(missing)}\n"
    return source[: first.start()] + line + source[first.start() :]


def wrap(source: str) -> str:
    """Return *source* with its slugs wrapped, and their types imported."""
    found = list(_slugs_in(ast.parse(source)))
    lines = [line.encode() for line in source.splitlines(keepends=True)]
    # From the end, so that what is before a literal stays where it was.
    for node, slug in sorted(
        found,
        key=lambda item: (item[0].lineno, item[0].col_offset),
        reverse=True,
    ):
        last, end = (node.end_lineno or 0) - 1, node.end_col_offset or 0
        lines[last] = lines[last][:end] + b")" + lines[last][end:]
        first, start = node.lineno - 1, node.col_offset
        lines[first] = lines[first][:start] + f"{slug}(".encode() + lines[first][start:]
    wrapped = b"".join(lines).decode()
    return _with_import(wrapped, {slug for _, slug in found})


def main() -> None:
    """Rewrite the Python files under the directories given as arguments."""
    for root in map(Path, sys.argv[1:]):
        for path in sorted(root.rglob("*.py")) if root.is_dir() else [root]:
            source = path.read_text()
            wrapped = source if path.name in SKIPPED else wrap(source)
            if wrapped != source:
                path.write_text(wrapped)


if __name__ == "__main__":
    main()
