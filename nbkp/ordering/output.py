"""Rendering the sync dependency graph as a tree, mermaid, ASCII art, JSON or HTML."""

import json
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path
from typing import TypedDict

from rich.console import Group, RenderableType
from rich.text import Text
from rich.tree import Tree

# Only `ordering graph -o mermaid-ascii` and `demo output` draw ASCII art.
lazy from mermaid_ascii import parse_mermaid, render_ascii

from nbkp.config import (
    ApfsMountConfig,
    Config,
    DiskImageMountConfig,
    FscryptMountConfig,
    GocryptfsMountConfig,
    MountConfig,
    RemoteVolume,
    ServiceSlug,
    SyncConfig,
    SyncEndpoint,
    SyncSlug,
    UdisksMountConfig,
    VeraCryptMountConfig,
    Volume,
)
from nbkp.config.output import format_retention
from nbkp.ordering.browser import ExportError, ExportProblem
from nbkp.ordering.graph import (
    build_adjacency,
    destination_node,
    sort_syncs,
    source_node,
)
from nbkp.policy import Severity
from nbkp.theme import severity_icon


def _endpoint_annotation(ep: SyncEndpoint) -> str:
    match (ep.snapshot_mode, ep.retention_rules):
        case ("none", _):
            return ""
        case (mode, None):
            return mode
        case (mode, retention_rules):
            return f"{mode}, {format_retention(retention_rules)}"


@dataclass(frozen=True)
class _Branch:
    """A sync, and the branches out of its destination endpoint."""

    sync: SyncConfig
    branches: tuple[_Branch, ...]


def _sync_forest(config: Config) -> list[tuple[str, tuple[_Branch, ...]]]:
    """
    Return each root, sorted, with the branches out of it.

    Config validation rejects self-syncs and dependency cycles, and shared destinations
    but for a repository, whose branches are then only below the first sync that writes
    it. So the endpoints form a forest: each one is left once, from a single root. A
    service ends its branch, and starts a tree of its own where a sync reads it.
    """
    children, roots = build_adjacency(config)
    first_writers = {
        config.destination_slug(sync): sync.slug
        for sync in reversed(config.syncs.values())
    }

    def branches(node: str) -> tuple[_Branch, ...]:
        return tuple(
            _Branch(
                sync,
                branches(slug)
                if (slug := config.destination_slug(sync)) is not None
                and first_writers[slug] == sync.slug
                else (),
            )
            for sync in children.get(node, [])
        )

    return [(root, branches(root)) for root in sorted(roots)]


def _depth_first(branches: tuple[_Branch, ...]) -> list[SyncConfig]:
    """Return the syncs in *branches*, each one before those downstream of it."""
    return [
        sync
        for branch in branches
        for sync in (branch.sync, *_depth_first(branch.branches))
    ]


def _mermaid_edge(config: Config, sync: SyncConfig) -> str:
    return f"    {source_node(sync)} -->|{sync.slug}| {destination_node(config, sync)}"


def build_mermaid_graph(config: Config) -> str:
    """
    Return the sync graph as mermaid ``graph LR`` source.

    Nodes are sync endpoints, services, or the outside end of a sync with only one. Each
    edge is a sync labelled with its slug, walked depth-first from each root in turn.
    """
    return "\n".join(
        [
            "graph LR",
            *(
                _mermaid_edge(config, sync)
                for _, branches in _sync_forest(config)
                for sync in _depth_first(branches)
            ),
        ],
    )


def format_mermaid_ascii_graph(config: Config) -> Text:
    """
    Format the ASCII-art graph as text, not markup.

    The ASCII art is drawing, and any bracket in it is a box character, not a style tag.
    """
    return Text(render_ascii(parse_mermaid(build_mermaid_graph(config))))


def build_rich_tree_sections(
    config: Config,
    sync_severities: dict[SyncSlug, Severity] | None = None,
) -> list[RenderableType]:
    """
    Build the sync tree sections, one per root.

    When *sync_severities* is given, each sync node's label is prefixed with the
    matching severity icon (``✓`` / ``⚠`` / ``✗``) so the tree doubles as a per-sync
    result summary. Syncs missing from the map render without an icon (e.g. config
    preview where no run results are available).
    """
    severities = sync_severities or {}

    def _add_branches(tree: Tree, branches: tuple[_Branch, ...]) -> None:
        for branch in branches:
            sync = branch.sync
            destination = config.destination_endpoint(sync)
            annotation = (
                _endpoint_annotation(destination) if destination is not None else ""
            )
            severity = severities.get(sync.slug)
            # Text, not markup: the slugs are the user's. Slug validation forbids
            # `[` today, but that is no reason to rely on it here.
            label = Text.assemble(
                *(
                    [Text.from_markup(severity_icon(severity)), " "]
                    if severity is not None
                    else []
                ),
                (sync.slug, "bold"),
                f" -> {destination_node(config, sync)}",
                *([f" ({annotation})"] if annotation else []),
                *([" (disabled)"] if not sync.enabled else []),
            )
            _add_branches(
                tree.add(label, style="dim" if not sync.enabled else ""),
                branch.branches,
            )

    def _tree(root: str, branches: tuple[_Branch, ...]) -> Tree:
        tree = Tree(Text(root, style="bold"))
        _add_branches(tree, branches)
        return tree

    return [_tree(root, branches) for root, branches in _sync_forest(config)]


def format_rich_tree_graph(config: Config) -> Group:
    """Format the sync graph as Rich trees, one per root endpoint, without icons."""
    return Group(*build_rich_tree_sections(config))


def format_mermaid_graph(config: Config) -> Text:
    """
    Return the exact mermaid text, ready to pipe into a renderer.

    A ``Text`` is never parsed for markup or emoji codes, nor highlighted. Print it with
    ``soft_wrap=True`` so long lines are neither wrapped nor cropped.
    """
    return Text(build_mermaid_graph(config))


class GraphJson(TypedDict):
    """What ``ordering graph --output json`` prints."""

    volumes: list[dict[str, object]]
    services: list[dict[str, object]]
    nodes: list[dict[str, object]]
    edges: list[dict[str, object]]  # noqa: DC06 -- read by page/graph.js
    run_order: list[SyncSlug]  # noqa: DC06 -- read by page/graph.js


def build_graph_json(config: Config) -> GraphJson:
    """
    Return the sync graph as JSON-ready data for ``--output json``.

    ``nodes`` holds each sync endpoint a sync uses, sorted by slug; ``edges``
    holds each sync, from its source to its destination endpoint, either of which is
    ``None`` for a sync that has only one. ``volumes`` and ``services`` hold what those
    refer to, and ``run_order`` the syncs in the order a run takes them.
    """
    nodes = [
        config.sync_endpoints[slug]
        for slug in sorted(
            {
                ep.slug
                for sync in config.syncs.values()
                for ep in config.endpoints_of(sync)
            },
        )
    ]
    syncs = config.syncs.values()
    volume_slugs = {ep.volume for ep in nodes}
    service_slugs = {_service_node(config, sync) for sync in syncs}

    return {
        "volumes": [
            _volume_json(volume)
            for slug, volume in config.volumes.items()
            if slug in volume_slugs
        ],
        "services": [
            {"slug": slug, "type": service.type}
            for slug, service in config.services.items()
            if slug in service_slugs
        ],
        "nodes": [
            {
                "slug": ep.slug,
                "volume": ep.volume,
                "subdir": ep.subdir,
                "snapshot_mode": ep.snapshot_mode,
                "retention_rules": None
                if ep.retention_rules is None
                else ep.retention_rules.model_dump(),
            }
            for ep in nodes
        ],
        "edges": [
            {
                "sync": sync.slug,
                "type": sync.type,
                "source": config.source_slug(sync),
                "destination": config.destination_slug(sync),
                "service": _service_node(config, sync),
                "enabled": sync.enabled,
            }
            for sync in syncs
        ],
        "run_order": sort_syncs(config, config.syncs),
    }


def _service_node(config: Config, sync: SyncConfig) -> ServiceSlug | None:
    """Return the service that is one end of *sync*, if it is one."""
    # One whose repository is in a sync endpoint is drawn as that endpoint.
    return config.service_slug(sync) if len(config.endpoints_of(sync)) == 1 else None


def _is_encrypted(mount: MountConfig | None) -> bool:
    match mount:
        case None:
            return False
        case UdisksMountConfig():
            return mount.encryption is not None
        case ApfsMountConfig() | DiskImageMountConfig() | VeraCryptMountConfig():
            return mount.passphrase_id is not None
        case GocryptfsMountConfig() | FscryptMountConfig():
            return True


def _volume_json(volume: Volume) -> dict[str, object]:
    return {
        "slug": volume.slug,
        "ssh_endpoint": (
            volume.ssh_endpoint if isinstance(volume, RemoteVolume) else None
        ),
        "mount_engine": volume.mount.engine if volume.mount is not None else None,
        "encrypted": _is_encrypted(volume.mount),
    }


def render_html_graph(config: Config) -> str:
    """
    Return the sync graph as one HTML page that needs no other file, and no network.

    The page draws it from the data of :func:`build_graph_json`, which it holds.
    """
    page = files("nbkp.ordering") / "page"

    def read(name: str) -> str:
        return (page / name).read_text(encoding="utf-8")

    # The data comes last: a slug or a path in it is never taken for a placeholder.
    return (
        read("graph.html")
        .replace("/* graph.css */", read("graph.css"))
        .replace("/* graph.js */", read("graph.js"))
        .replace("{graph.json}", _json_for_html(build_graph_json(config)))
    )


VIDEO_NEEDS_FILE = (
    "Error: a video is no text to print. Say where to write it:"
    " nbkp ordering graph -o mp4 -f backup-graph.mp4"
)


def format_no_directory(file: Path) -> str:
    """Return the error for a *file* to write in a directory that does not exist."""
    return f"Error: cannot write {file}: there is no directory {file.parent}."


def format_graph_write_failed(file: Path, error: OSError) -> str:
    """Return the error for a graph that could not be written to *file*."""
    return f"Error: cannot write {file}: {error.strerror or error}."


def format_export_error(e: ExportError) -> Text:
    """Return why the graph could not be exported, and what to do about it."""
    match e.problem:
        case ExportProblem.NO_BROWSER:
            message = (
                "this takes Chrome, Edge, Brave or Chromium, and none was found."
                " With another browser, make the page with -o html and export from it"
            )
        case ExportProblem.BROWSER_STOPPED:
            message = "the browser stopped, or did not answer in time"
        case ExportProblem.NOTHING_TO_PLAY:
            message = "no sync is enabled, so there is nothing to play"
        case ExportProblem.NO_MP4:
            message = "this browser cannot write MP4: install Chrome"
        case ExportProblem.PAGE_FAILED:
            message = "the page could not export the graph"
    return Text(f"Error: {message}{f' ({e.detail})' if e.detail else ''}.")


def _json_for_html(data: object) -> str:
    """Return *data* as JSON in which no text can end the ``<script>`` around it."""
    return json.dumps(data).replace("<", "\\u003c")
