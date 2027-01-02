"""Tests for ordering output rendering: the sync tree and the graph formats."""

import json
import re
from io import StringIO
from pathlib import Path

import pytest
from rich.console import Console, RenderableType

from nbkp.cli import app
from nbkp.config import (
    CommandSyncConfig,
    Config,
    DiskImageMountConfig,
    LocalVolume,
    LuksEncryptionConfig,
    MountConfig,
    RcloneService,
    RcloneSyncConfig,
    RemoteVolume,
    ResticService,
    ResticSyncConfig,
    RetentionConfig,
    RsyncSyncConfig,
    SnapshotsConfig,
    SshEndpoint,
    SyncEndpoint,
    SyncSlug,
    UdisksMountConfig,
)
from nbkp.config.testkit import write_config
from nbkp.ordering.output import (
    build_graph_json,
    build_mermaid_graph,
    build_rich_tree_sections,
    format_mermaid_ascii_graph,
    format_mermaid_graph,
    format_rich_tree_graph,
    render_html_graph,
)
from nbkp.policy import Severity
from tests.fakes import fake_runtime
from tests.fixtures.cli import runner


def _render(renderable: RenderableType) -> str:
    buf = StringIO()
    Console(file=buf, highlight=False, markup=True, force_terminal=False).print(
        renderable,
    )
    return buf.getvalue()


def _two_sync_chain_config() -> Config:
    """
    Build an A → B → C config.

    source-a → ep-b (via sync-ab) → ep-c (via sync-bc).
    """
    return Config(
        volumes={"vol": LocalVolume(slug="vol", path="/mnt/vol")},
        sync_endpoints={
            "ep-a": SyncEndpoint(slug="ep-a", volume="vol", subdir="a"),
            "ep-b": SyncEndpoint(slug="ep-b", volume="vol", subdir="b"),
            "ep-c": SyncEndpoint(slug="ep-c", volume="vol", subdir="c"),
        },
        syncs={
            "sync-ab": RsyncSyncConfig(
                slug="sync-ab",
                source="ep-a",
                destination="ep-b",
            ),
            "sync-bc": RsyncSyncConfig(
                slug="sync-bc",
                source="ep-b",
                destination="ep-c",
            ),
        },
    )


class TestBuildRichTreeSectionsSeverity:
    def test_no_severities_renders_without_icons(self) -> None:
        """When no sync_severities dict is given, the tree shows no icons."""
        trees = build_rich_tree_sections(_two_sync_chain_config())
        rendered = "\n".join(_render(t) for t in trees)
        assert "✓" not in rendered
        assert "⚠" not in rendered
        assert "✗" not in rendered
        assert "sync-ab" in rendered
        assert "sync-bc" in rendered

    def test_severities_prefix_each_sync_label(self) -> None:
        """Provided severities show up as icons before each sync's label."""
        config = _two_sync_chain_config()
        severities = {
            SyncSlug("sync-ab"): Severity.OK,
            SyncSlug("sync-bc"): Severity.WARNING,
        }
        trees = build_rich_tree_sections(config, severities)
        rendered = "\n".join(_render(t) for t in trees)
        assert "✓" in rendered
        assert "⚠" in rendered

    def test_missing_severity_renders_without_icon(self) -> None:
        """Syncs not in the severities dict appear without an icon (defensive)."""
        config = _two_sync_chain_config()
        severities = {SyncSlug("sync-ab"): Severity.OK}
        trees = build_rich_tree_sections(config, severities)
        rendered = "\n".join(_render(t) for t in trees)
        assert "✓" in rendered  # from sync-ab
        assert "sync-bc" in rendered

    def test_a_slug_that_looks_like_markup_is_printed_as_is(self) -> None:
        # Slug validation forbids brackets; model_copy skips it, as a future
        # looser slug rule would.
        config = _two_sync_chain_config()
        sync = config.syncs[SyncSlug("sync-ab")].model_copy(
            update={"slug": "[red]ab[/red]"},
        )
        config = config.model_copy(
            update={"syncs": {**config.syncs, "sync-ab": sync}},
        )

        rendered = "\n".join(_render(t) for t in build_rich_tree_sections(config))

        assert "[red]ab[/red] -> ep-b" in rendered

    def test_error_severity_renders_cross(self) -> None:
        config = _two_sync_chain_config()
        severities = {
            SyncSlug("sync-ab"): Severity.ERROR,
            SyncSlug("sync-bc"): Severity.OK,
        }
        trees = build_rich_tree_sections(config, severities)
        rendered = "\n".join(_render(t) for t in trees)
        assert "✗" in rendered
        assert "✓" in rendered


def _chain_config() -> Config:
    """Config with a chain: A -> B -> C and A -> D."""
    return Config(
        volumes={
            "laptop": LocalVolume(slug="laptop", path="/mnt/laptop"),
            "server": LocalVolume(slug="server", path="/mnt/server"),
            "usb": LocalVolume(slug="usb", path="/mnt/usb"),
            "offsite": LocalVolume(slug="offsite", path="/mnt/offsite"),
        },
        sync_endpoints={
            "laptop-docs": SyncEndpoint(
                slug="laptop-docs",
                volume="laptop",
                subdir="docs",
            ),
            "server-docs": SyncEndpoint(
                slug="server-docs",
                volume="server",
                subdir="docs",
                snapshots=SnapshotsConfig(
                    engine="btrfs",
                    retention_rules=RetentionConfig(last=10),
                ),
            ),
            "usb-docs": SyncEndpoint(
                slug="usb-docs",
                volume="usb",
                subdir="docs",
                snapshots=SnapshotsConfig(
                    engine="hard-link",
                    retention_rules=RetentionConfig(last=5),
                ),
            ),
            "offsite-docs": SyncEndpoint(
                slug="offsite-docs",
                volume="offsite",
                subdir="docs",
            ),
        },
        syncs={
            "laptop-to-server": RsyncSyncConfig(
                slug="laptop-to-server",
                source="laptop-docs",
                destination="server-docs",
            ),
            "server-to-usb": RsyncSyncConfig(
                slug="server-to-usb",
                source="server-docs",
                destination="usb-docs",
            ),
            "laptop-to-offsite": RsyncSyncConfig(
                slug="laptop-to-offsite",
                source="laptop-docs",
                destination="offsite-docs",
                enabled=False,
            ),
        },
    )


_UUID = "5941f273-f73c-44c5-a3ef-fae7248db1b6"


def _config_of_one_sync(
    volume: LocalVolume | RemoteVolume | None = None,
    *,
    subdir: str = "docs",
) -> Config:
    return Config(
        ssh_endpoints={"nas": SshEndpoint(slug="nas", host="nas")},
        volumes={"vol": volume or LocalVolume(slug="vol", path="/vol")},
        services={"cloud": RcloneService(slug="cloud", type="rclone", remote="cloud")},
        sync_endpoints={"docs": SyncEndpoint(slug="docs", volume="vol", subdir=subdir)},
        syncs={
            "docs-to-cloud": RcloneSyncConfig(
                slug="docs-to-cloud",
                type="rclone",
                source="docs",
                destination="cloud",
                path="docs",
            ),
        },
    )


class TestBuildMermaidGraph:
    def test_contains_graph_header(self) -> None:
        cfg = _chain_config()
        result = build_mermaid_graph(cfg)
        assert result.startswith("graph LR")

    def test_contains_all_edges(self) -> None:
        cfg = _chain_config()
        result = build_mermaid_graph(cfg)
        assert "laptop-docs -->|laptop-to-server| server-docs" in result
        assert "server-docs -->|server-to-usb| usb-docs" in result
        assert "laptop-docs -->|laptop-to-offsite| offsite-docs" in result

    def test_chain_order(self) -> None:
        """Upstream edges appear before downstream edges."""
        cfg = _chain_config()
        result = build_mermaid_graph(cfg)
        lines = result.splitlines()
        laptop_to_server_idx = next(
            i for i, line in enumerate(lines) if "laptop-to-server" in line
        )
        server_to_usb_idx = next(
            i for i, line in enumerate(lines) if "server-to-usb" in line
        )
        assert laptop_to_server_idx < server_to_usb_idx


class TestFormatMermaidGraph:
    def test_output_is_exact_mermaid_text(self) -> None:
        # Lines wider than the console must not be wrapped, and ``|``/``>``
        # must not be highlighted: the output is piped into mermaid.
        cfg = _chain_config()
        buf = StringIO()
        Console(file=buf, width=20).print(format_mermaid_graph(cfg), soft_wrap=True)
        assert buf.getvalue() == build_mermaid_graph(cfg) + "\n"

    def test_command_prints_exact_mermaid_text(self, tmp_path: Path) -> None:
        cfg = _chain_config()
        config_path = write_config(tmp_path, cfg)
        result = runner.invoke(
            app,
            ["ordering", "graph", "-c", str(config_path), "-o", "mermaid"],
            obj=fake_runtime(),
            env={"COLUMNS": "20"},
        )
        assert result.exit_code == 0, result.output
        assert result.output == build_mermaid_graph(cfg) + "\n"

    @pytest.mark.parametrize(
        ("output", "expected"),
        [
            ("human", "laptop-to-server"),
            ("json", '"edges"'),
            ("mermaid-ascii", "laptop-docs"),
        ],
    )
    def test_each_output_format_draws_the_graph(
        self,
        tmp_path: Path,
        output: str,
        expected: str,
    ) -> None:
        """``-o`` selects the drawing too: there is no separate format flag."""
        config_path = write_config(tmp_path, _chain_config())
        result = runner.invoke(
            app,
            ["ordering", "graph", "-c", str(config_path), "-o", output],
            obj=fake_runtime(),
        )
        assert result.exit_code == 0, result.output
        assert expected in result.output


class TestFormatMermaidAsciiGraph:
    def test_renders_without_error(self) -> None:
        cfg = _chain_config()
        buf = StringIO()
        console = Console(file=buf, highlight=False, markup=False)
        console.print(format_mermaid_ascii_graph(cfg))
        output = buf.getvalue()
        assert "laptop-docs" in output
        assert "server-docs" in output
        assert "usb-docs" in output


class TestFormatRichTreeGraph:
    def test_contains_root_and_sync_slugs(self) -> None:
        cfg = _chain_config()
        buf = StringIO()
        console = Console(file=buf, highlight=False, markup=False)
        console.print(format_rich_tree_graph(cfg))
        output = buf.getvalue()
        assert "laptop-docs" in output
        assert "laptop-to-server" in output
        assert "server-docs" in output
        assert "server-to-usb" in output
        assert "usb-docs" in output

    def test_shows_snapshot_annotations(self) -> None:
        cfg = _chain_config()
        buf = StringIO()
        console = Console(file=buf, highlight=False, markup=False)
        console.print(format_rich_tree_graph(cfg))
        output = buf.getvalue()
        assert "btrfs, keep 10 last" in output
        assert "hard-link, keep 5 last" in output

    def test_shows_disabled_sync(self) -> None:
        cfg = _chain_config()
        buf = StringIO()
        console = Console(file=buf, highlight=False, markup=False)
        console.print(format_rich_tree_graph(cfg))
        output = buf.getvalue()
        assert "laptop-to-offsite" in output
        assert "(disabled)" in output

    def test_no_annotation_for_no_snapshots(self) -> None:
        cfg = _chain_config()
        buf = StringIO()
        console = Console(file=buf, highlight=False, markup=False)
        console.print(format_rich_tree_graph(cfg))
        output = buf.getvalue()
        # offsite-docs has no snapshots — line should not have parens
        # except for (disabled)
        for line in output.splitlines():
            if "offsite-docs" in line:
                assert "btrfs" not in line
                assert "hard-link" not in line


class TestBuildGraphJson:
    def test_json_has_nodes_and_edges(self) -> None:
        cfg = _chain_config()
        result = build_graph_json(cfg)
        assert "nodes" in result
        assert "edges" in result

    def test_node_count(self) -> None:
        cfg = _chain_config()
        result = build_graph_json(cfg)
        assert len(result["nodes"]) == 4

    def test_edge_count(self) -> None:
        cfg = _chain_config()
        result = build_graph_json(cfg)
        assert len(result["edges"]) == 3

    def test_node_fields(self) -> None:
        cfg = _chain_config()
        result = build_graph_json(cfg)
        node_map = {n["slug"]: n for n in result["nodes"]}
        server = node_map["server-docs"]
        assert server["volume"] == "server"
        assert server["subdir"] == "docs"
        assert server["snapshot_mode"] == "btrfs"
        assert server["retention_rules"] == RetentionConfig(last=10).model_dump()

    def test_edge_fields(self) -> None:
        cfg = _chain_config()
        result = build_graph_json(cfg)
        edge_map = {e["sync"]: e for e in result["edges"]}
        edge = edge_map["laptop-to-server"]
        assert edge["source"] == "laptop-docs"
        assert edge["destination"] == "server-docs"
        assert edge["type"] == "rsync"
        assert edge["service"] is None
        assert edge["enabled"] is True

    def test_disabled_edge(self) -> None:
        cfg = _chain_config()
        result = build_graph_json(cfg)
        edge_map = {e["sync"]: e for e in result["edges"]}
        assert edge_map["laptop-to-offsite"]["enabled"] is False

    def test_volumes_say_where_they_are(self) -> None:
        cfg = _config_of_one_sync(
            RemoteVolume(slug="vol", ssh_endpoint="nas", path="/vol"),
        )
        assert [v["ssh_endpoint"] for v in build_graph_json(cfg)["volumes"]] == ["nas"]
        volumes = build_graph_json(_chain_config())["volumes"]
        assert {v["ssh_endpoint"] for v in volumes} == {None}

    @pytest.mark.parametrize(
        ("mount", "encrypted"),
        [
            (None, False),
            (UdisksMountConfig(device_uuid=_UUID), False),
            (
                UdisksMountConfig(
                    device_uuid=_UUID,
                    encryption=LuksEncryptionConfig(passphrase_id="drive"),
                ),
                True,
            ),
            (DiskImageMountConfig(image="/image.dmg"), False),
            (DiskImageMountConfig(image="/image.dmg", passphrase_id="image"), True),
        ],
    )
    def test_volumes_say_whether_they_are_encrypted(
        self,
        mount: MountConfig | None,
        *,
        encrypted: bool,
    ) -> None:
        cfg = _config_of_one_sync(LocalVolume(slug="vol", path="/vol", mount=mount))
        [volume] = build_graph_json(cfg)["volumes"]
        assert volume["encrypted"] is encrypted

    def test_a_service_is_listed_and_named_by_its_sync(self) -> None:
        result = build_graph_json(_config_of_one_sync())
        assert result["services"] == [{"slug": "cloud", "type": "rclone"}]
        assert [e["service"] for e in result["edges"]] == ["cloud"]

    def test_a_repository_on_a_volume_is_drawn_as_its_endpoint(self) -> None:
        cfg = Config(
            volumes={"vol": LocalVolume(slug="vol", path="/vol")},
            services={
                "repo": ResticService(
                    slug="repo",
                    type="restic",
                    sync_endpoint="drive",
                    credential_id="p",
                ),
            },
            sync_endpoints={
                "docs": SyncEndpoint(slug="docs", volume="vol", subdir="docs"),
                "drive": SyncEndpoint(slug="drive", volume="vol", subdir="drive"),
            },
            syncs={
                "s": ResticSyncConfig(
                    slug="s",
                    source="docs",
                    destination="repo",
                ),
            },
        )
        graph = build_graph_json(cfg)
        [edge] = graph["edges"]
        assert (edge["destination"], edge["service"]) == ("drive", None)
        assert graph["services"] == []
        assert build_mermaid_graph(cfg).endswith("docs -->|s| drive")

    def test_what_reads_a_repository_is_drawn_once(self) -> None:
        """Below the first sync that writes it, however many others do."""
        endpoints = ("docs", "photos", "drive", "copy")
        cfg = Config(
            volumes={"vol": LocalVolume(slug="vol", path="/vol")},
            services={
                "repo": ResticService(
                    slug="repo",
                    type="restic",
                    sync_endpoint="drive",
                    credential_id="p",
                ),
            },
            sync_endpoints={
                slug: SyncEndpoint(slug=slug, volume="vol", subdir=slug)
                for slug in endpoints
            },
            syncs={
                **{
                    f"back-up-{source}": ResticSyncConfig(
                        slug=f"back-up-{source}",
                        source=source,
                        destination="repo",
                    )
                    for source in ("docs", "photos")
                },
                "again": RsyncSyncConfig(
                    slug="again",
                    source="drive",
                    destination="copy",
                ),
            },
        )
        assert build_mermaid_graph(cfg).splitlines() == [
            "graph LR",
            "    docs -->|back-up-docs| drive",
            "    drive -->|again| copy",
            "    photos -->|back-up-photos| drive",
        ]

    def test_run_order_has_each_sync_after_those_it_depends_on(self) -> None:
        order = [str(slug) for slug in build_graph_json(_chain_config())["run_order"]]
        assert sorted(order) == [
            "laptop-to-offsite",
            "laptop-to-server",
            "server-to-usb",
        ]
        assert order.index("laptop-to-server") < order.index("server-to-usb")

    def test_json_serializable(self) -> None:
        cfg = _chain_config()
        result = build_graph_json(cfg)
        serialized = json.dumps(result)
        assert isinstance(serialized, str)


class TestRenderHtmlGraph:
    @staticmethod
    def _data(page: str) -> object:
        _, _, rest = page.partition('<script type="application/json" id="data">')
        return json.loads(rest.partition("</script>")[0])

    def test_page_holds_the_data_of_the_graph(self) -> None:
        cfg = _chain_config()
        assert self._data(render_html_graph(cfg)) == build_graph_json(cfg)

    def test_page_needs_no_other_file(self) -> None:
        page = render_html_graph(_chain_config())
        assert not re.search(r"/\* graph\.(css|js) \*/|<link|\ssrc=", page)
        assert "default-src 'none'" in page

    @pytest.mark.parametrize(
        "subdir",
        ["</script><script>alert(1)", "<!--<script>", "/* graph.js */ {graph.json} é"],
    )
    def test_text_of_the_config_stays_data(self, subdir: str) -> None:
        cfg = _config_of_one_sync(subdir=subdir)
        page = render_html_graph(cfg)
        assert page.count("</script>") == 2
        assert self._data(page) == build_graph_json(cfg)

    @pytest.mark.parametrize("output", ["human", "json", "mermaid", "html"])
    def test_file_holds_what_is_printed_without_it(
        self,
        tmp_path: Path,
        output: str,
    ) -> None:
        config = str(write_config(tmp_path, _chain_config()))
        args = ["ordering", "graph", "-c", config, "-o", output]
        file = tmp_path / "graph"

        printed = runner.invoke(app, args, obj=fake_runtime())
        written = runner.invoke(app, [*args, "-f", str(file)], obj=fake_runtime())

        assert written.exit_code == 0, written.output
        assert written.stdout == ""
        assert file.read_text(encoding="utf-8") == printed.stdout

    def test_command_prints_the_page(self, tmp_path: Path) -> None:
        cfg = _chain_config()
        result = runner.invoke(
            app,
            ["ordering", "graph", "-c", str(write_config(tmp_path, cfg)), "-o", "html"],
            obj=fake_runtime(),
        )
        assert result.exit_code == 0, result.output
        assert result.output == render_html_graph(cfg)


class TestSyncsWithOneEndpoint:
    """fetch → ep-a → copy → ep-b → send, where fetch and send have one endpoint."""

    @staticmethod
    def _config() -> Config:
        return Config(
            volumes={"vol": LocalVolume(slug="vol", path="/mnt/vol")},
            sync_endpoints={
                "ep-a": SyncEndpoint(slug="ep-a", volume="vol", subdir="a"),
                "ep-b": SyncEndpoint(slug="ep-b", volume="vol", subdir="b"),
            },
            syncs={
                "fetch": CommandSyncConfig(
                    slug="fetch",
                    destination="ep-a",
                    command=["fetch"],
                ),
                "copy": RsyncSyncConfig(
                    slug="copy",
                    source="ep-a",
                    destination="ep-b",
                ),
                "send": CommandSyncConfig(
                    slug="send",
                    source="ep-b",
                    command=["send"],
                ),
            },
        )

    def test_mermaid_names_the_outside_end_after_the_sync(self) -> None:
        assert build_mermaid_graph(self._config()).splitlines()[1:] == [
            "    command.fetch -->|fetch| ep-a",
            "    ep-a -->|copy| ep-b",
            "    ep-b -->|send| command.send",
        ]

    def test_ascii_graph_draws_the_outside_ends(self) -> None:
        art = _render(format_mermaid_ascii_graph(self._config()))
        assert "command.fetch" in art
        assert "command.send" in art

    def test_tree_is_rooted_at_the_outside_end(self) -> None:
        lines = _render(format_rich_tree_graph(self._config())).splitlines()
        assert lines[0].strip() == "command.fetch"
        assert lines[-1].endswith("send -> command.send")

    def test_json_leaves_out_the_missing_end(self) -> None:
        graph = build_graph_json(self._config())
        assert [n["slug"] for n in graph["nodes"]] == ["ep-a", "ep-b"]
        assert [(e["source"], e["destination"]) for e in graph["edges"]] == [
            (None, "ep-a"),
            ("ep-a", "ep-b"),
            ("ep-b", None),
        ]


class TestSyncsWithAService:
    """ep-a → upload → cloud, and cloud → download → ep-b → copy → ep-c."""

    _CONFIG = Config(
        volumes={"vol": LocalVolume(slug="vol", path="/mnt/vol")},
        services={"cloud": RcloneService(slug="cloud", type="rclone", remote="b2")},
        sync_endpoints={
            slug: SyncEndpoint(slug=slug, volume="vol", subdir=slug)
            for slug in ("ep-a", "ep-b", "ep-c")
        },
        syncs={
            "upload": RcloneSyncConfig(
                slug="upload",
                source="ep-a",
                destination="cloud",
                path="a",
            ),
            "download": RcloneSyncConfig(
                slug="download",
                source="cloud",
                destination="ep-b",
                path="b",
            ),
            "copy": RsyncSyncConfig(slug="copy", source="ep-b", destination="ep-c"),
        },
    )

    def test_mermaid_has_the_service_as_a_node(self) -> None:
        assert build_mermaid_graph(self._CONFIG).splitlines()[1:] == [
            "    cloud -->|download| ep-b",
            "    ep-b -->|copy| ep-c",
            "    ep-a -->|upload| cloud",
        ]

    def test_tree_ends_at_the_service_and_starts_again_from_it(self) -> None:
        lines = _render(format_rich_tree_graph(self._CONFIG)).splitlines()
        assert [line.rstrip() for line in lines] == [
            "cloud",
            "└── download -> ep-b",
            "    └── copy -> ep-c",
            "ep-a",
            "└── upload -> cloud",
        ]

    def test_tree_goes_on_from_a_cloud_folder_that_another_sync_reads(self) -> None:
        download = self._CONFIG.syncs[SyncSlug("download")]
        relayed = download.model_copy(update={"path": "a"})
        syncs = {**self._CONFIG.syncs, relayed.slug: relayed}
        config = self._CONFIG.model_copy(update={"syncs": syncs})

        lines = _render(format_rich_tree_graph(config)).splitlines()

        assert [line.rstrip() for line in lines] == [
            "ep-a",
            "└── upload -> cloud",
            "    └── download -> ep-b",
            "        └── copy -> ep-c",
        ]
        assert build_graph_json(config)["run_order"] == ["upload", "download", "copy"]

    def test_json_tells_the_service_from_the_endpoints(self) -> None:
        graph = build_graph_json(self._CONFIG)
        assert [n["slug"] for n in graph["nodes"]] == ["ep-a", "ep-b", "ep-c"]
        assert [
            (e["source"], e["destination"], e["service"]) for e in graph["edges"]
        ] == [
            ("ep-a", None, "cloud"),
            (None, "ep-b", "cloud"),
            ("ep-b", "ep-c", None),
        ]
