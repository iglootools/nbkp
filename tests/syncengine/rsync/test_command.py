import shlex
import subprocess
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Unpack

import pytest

from nbkp.config import (
    Config,
    LocalVolume,
    RemoteVolume,
    RsyncOptions,
    RsyncSyncConfig,
    SnapshotsConfig,
    SshEndpoint,
    Volume,
    every_preset,
    system_files_anywhere,
    system_files_at_root,
)
from nbkp.remote.resolution import resolve_all_endpoints
from nbkp.snapshotengine.common import create_snapshot_timestamp
from nbkp.syncengine.process import (
    NO_FILES,
    NO_SECRETS,
    Secrets,
    SentFiles,
    StopMethod,
    stoppable_remote_command,
)
from nbkp.syncengine.rsync.command import (
    ProgressMode,
    build_rsync_command,
    compares_permissions,
    run_rsync,
)
from tests.fakes import completed
from tests.fixtures.config import SyncFields, two_volume_config

_SSH_KEY = str(Path("~/.ssh/key").expanduser())


@pytest.mark.parametrize(
    ("options", "compares"),
    [
        (RsyncOptions(), True),
        (RsyncOptions(extra_options=["--no-perms"]), False),
        (RsyncOptions(extra_options=["--no-p"]), False),
        (RsyncOptions(extra_options=["--no-perms", "-p"]), True),
        (RsyncOptions(default_options_override=["-rlt"]), False),
        (RsyncOptions(default_options_override=["--archive"]), True),
    ],
)
def test_the_last_option_about_permissions_decides(
    options: RsyncOptions,
    *,
    compares: bool,
) -> None:
    sync, _ = two_volume_config(rsync_options=options)
    assert compares_permissions(sync) is compares


_AT_ROOT = system_files_at_root(every_preset())
_HIDES_AT_ROOT = [f"--filter=H /{name}" for name in _AT_ROOT]
_PROTECTS_AT_ROOT = [f"--filter=P /{name}" for name in _AT_ROOT]
_HIDES_ANYWHERE = [f"--filter=H {n}" for n in system_files_anywhere(every_preset())]


@pytest.mark.parametrize(
    ("src_subdir", "dst_subdir", "dest_suffix", "expected"),
    [
        (None, None, None, [*_HIDES_AT_ROOT, *_PROTECTS_AT_ROOT]),
        # What is written there is a folder of the volume, not the volume.
        (None, None, "staging", _HIDES_AT_ROOT),
        (None, "backup", None, _HIDES_AT_ROOT),
        ("photos", None, None, _PROTECTS_AT_ROOT),
        ("photos", "backup", None, []),
    ],
)
def test_system_files_are_left_alone_at_the_root_of_a_volume(
    src_subdir: str | None,
    dst_subdir: str | None,
    dest_suffix: str | None,
    expected: list[str],
) -> None:
    sync, config = two_volume_config(src_subdir=src_subdir, dst_subdir=dst_subdir)
    cmd = build_rsync_command(
        sync,
        config,
        resolved_endpoints={},
        dest_suffix=dest_suffix,
    )
    assert [arg for arg in cmd if arg.startswith(("--filter=H /", "--filter=P /"))] == (
        expected
    )


def test_only_the_chosen_presets_apply() -> None:
    sync, config = two_volume_config()
    chosen = sync.model_copy(update={"system_filters": ["linux"]})
    cmd = build_rsync_command(chosen, config, resolved_endpoints={})
    assert "--filter=H /lost+found/" in cmd
    assert "--filter=H .DS_Store" not in cmd

    none = sync.model_copy(update={"system_filters": []})
    cmd = build_rsync_command(none, config, resolved_endpoints={})
    assert [arg for arg in cmd if arg.startswith("--filter")] == [
        "--filter=H .nbkp-*",
        "--filter=P .nbkp-*",
    ]


class TestBuildRsyncCommandLocalToLocal:
    def test_command_copies_between_local_paths(self) -> None:
        sync, config = two_volume_config(src_subdir="photos", dst_subdir="backup")

        cmd = build_rsync_command(sync, config, resolved_endpoints={})
        assert cmd == [
            "rsync",
            "-a",
            "--delete",
            "--delete-excluded",
            "--partial-dir=.rsync-partial",
            "--safe-links",
            "--filter=H .nbkp-*",
            "--filter=P .nbkp-*",
            *_HIDES_ANYWHERE,
            "/mnt/src/photos/",
            "/mnt/dst/backup/",
        ]

    def test_dry_run_flag_added_when_dry_run(self) -> None:
        sync, config = two_volume_config()

        cmd = build_rsync_command(sync, config, dry_run=True, resolved_endpoints={})
        assert "--dry-run" in cmd

    def test_link_dest(self) -> None:
        sync, config = two_volume_config()

        cmd = build_rsync_command(
            sync,
            config,
            link_dest="../../snapshots/2024-01-01T00:00:00.000Z",
            resolved_endpoints={},
        )
        assert "--link-dest=../../snapshots/2024-01-01T00:00:00.000Z" in cmd


class TestBuildRsyncCommandLocalToRemote:
    def test_command_pushes_over_ssh(self) -> None:
        sync, config = two_volume_config(
            dst=RemoteVolume(
                slug="dst",
                ssh_endpoint="nas-server",
                path="/backup",
            ),
            ssh_endpoints=[
                SshEndpoint(
                    slug="nas-server",
                    host="nas.local",
                    port=5022,
                    user="backup",
                    key="~/.ssh/key",
                ),
            ],
            src_subdir="photos",
            dst_subdir="photos",
        )
        resolved = resolve_all_endpoints(config)

        cmd = build_rsync_command(sync, config, resolved_endpoints=resolved)
        assert cmd == [
            "rsync",
            "-a",
            "--delete",
            "--delete-excluded",
            "--partial-dir=.rsync-partial",
            "--safe-links",
            "--filter=H .nbkp-*",
            "--filter=P .nbkp-*",
            *_HIDES_ANYWHERE,
            "--protect-args",
            "-e",
            (
                "ssh -o ConnectTimeout=10 -o BatchMode=yes"
                " -o ServerAliveInterval=15 -p 5022"
                f" -o IdentitiesOnly=yes -i {_SSH_KEY}"
            ),
            "/mnt/src/photos/",
            "backup@nas.local:/backup/photos/",
        ]


class TestBuildRsyncCommandRemoteToLocal:
    def test_command_pulls_over_ssh(self) -> None:
        sync, config = two_volume_config(
            src=RemoteVolume(
                slug="src",
                ssh_endpoint="server",
                path="/data",
            ),
            ssh_endpoints=[
                SshEndpoint(
                    slug="server",
                    host="server.local",
                    user="admin",
                ),
            ],
            dst_subdir="backup",
        )
        resolved = resolve_all_endpoints(config)

        cmd = build_rsync_command(sync, config, resolved_endpoints=resolved)
        assert cmd == [
            "rsync",
            "-a",
            "--delete",
            "--delete-excluded",
            "--partial-dir=.rsync-partial",
            "--safe-links",
            "--filter=H .nbkp-*",
            "--filter=P .nbkp-*",
            *_HIDES_AT_ROOT,
            *_HIDES_ANYWHERE,
            "--protect-args",
            "-e",
            "ssh -o ConnectTimeout=10 -o BatchMode=yes -o ServerAliveInterval=15",
            "admin@server.local:/data/",
            "/mnt/dst/backup/",
        ]


class TestBuildRsyncCommandRemoteToRemoteSameServer:
    """
    Rsync uses local paths when both volumes resolve to the same SSH endpoint.

    No inner SSH.
    """

    def _simple_config(
        self,
        server: SshEndpoint | None = None,
        extra_endpoints: Sequence[SshEndpoint] = (),
        *,
        src_subdir: str | None = None,
        dst_subdir: str | None = None,
        **sync_fields: Unpack[SyncFields],
    ) -> tuple[RsyncSyncConfig, Config]:
        srv = server or SshEndpoint(
            slug="nas",
            host="nas.local",
            port=5022,
            user="backup",
            key="~/.ssh/key",
        )
        return two_volume_config(
            src=RemoteVolume(slug="src", ssh_endpoint="nas", path="/data/src"),
            dst=RemoteVolume(slug="dst", ssh_endpoint="nas", path="/data/dst"),
            ssh_endpoints=[srv, *extra_endpoints],
            src_subdir=src_subdir,
            dst_subdir=dst_subdir,
            **sync_fields,
        )

    def test_command_runs_rsync_on_the_server_with_local_paths(self) -> None:
        sync, config = self._simple_config(src_subdir="photos", dst_subdir="backup")
        resolved = resolve_all_endpoints(config)

        cmd = build_rsync_command(sync, config, resolved_endpoints=resolved)

        assert cmd[0] == "ssh"
        assert "backup@nas.local" in cmd

        inner = cmd[-1]
        assert inner.startswith("rsync")
        assert "-e 'ssh" not in inner
        assert "backup@nas.local:" not in inner
        assert "/data/src/photos/" in inner
        assert "/data/dst/backup/" in inner

    def test_dry_run_flag_added_when_dry_run(self) -> None:
        sync, config = self._simple_config()
        resolved = resolve_all_endpoints(config)

        cmd = build_rsync_command(
            sync,
            config,
            dry_run=True,
            resolved_endpoints=resolved,
        )
        inner = cmd[-1]
        assert "--dry-run" in inner

    def test_filters_quoted_when_given(self) -> None:
        # No filter file: config validation refuses one on a remote-to-remote
        # sync, whose rsync runs on the server.
        sync, config = self._simple_config(
            filters=["+ *.jpg", "- *.tmp", "dir-merge /.rsync-filter"],
        )
        resolved = resolve_all_endpoints(config)

        cmd = build_rsync_command(sync, config, resolved_endpoints=resolved)
        inner = cmd[-1]
        assert "'--filter=+ *.jpg'" in inner
        assert "'--filter=- *.tmp'" in inner
        assert "'--filter=dir-merge /.rsync-filter'" in inner

    def test_link_dest_added_when_given(self) -> None:
        sync, config = self._simple_config()
        resolved = resolve_all_endpoints(config)

        cmd = build_rsync_command(
            sync,
            config,
            link_dest="../../snapshots/2024-01-01T00:00:00.000Z",
            resolved_endpoints=resolved,
        )
        inner = cmd[-1]
        assert "--link-dest=../../snapshots/2024-01-01T00:00:00.000Z" in inner

    def test_destination_suffixed_when_suffix_given(self) -> None:
        sync, config = self._simple_config()
        resolved = resolve_all_endpoints(config)

        cmd = build_rsync_command(
            sync,
            config,
            resolved_endpoints=resolved,
            dest_suffix="snapshots/T1",
        )
        inner = cmd[-1]
        assert "/data/dst/snapshots/T1/" in inner

    def test_server_reached_through_proxy_when_proxied(self) -> None:
        bastion = SshEndpoint(
            slug="bastion",
            host="bastion.example.com",
            user="admin",
        )
        server = SshEndpoint(
            slug="nas",
            host="nas.internal",
            user="backup",
            proxy_jump="bastion",
        )
        sync, config = self._simple_config(
            server=server,
            extra_endpoints=[bastion],
        )
        resolved = resolve_all_endpoints(config)

        cmd = build_rsync_command(sync, config, resolved_endpoints=resolved)

        assert cmd[0] == "ssh"
        assert any("ProxyCommand=" in arg for arg in cmd)
        assert "backup@nas.internal" in cmd

        inner = cmd[-1]
        assert "-e 'ssh" not in inner
        assert "/data/src/" in inner
        assert "/data/dst/" in inner

    def test_progress_flags_added_when_per_file(self) -> None:
        sync, config = self._simple_config()
        resolved = resolve_all_endpoints(config)

        cmd = build_rsync_command(
            sync,
            config,
            progress=ProgressMode.PER_FILE,
            resolved_endpoints=resolved,
        )
        inner = cmd[-1]
        assert "-v" in inner
        assert "--progress" in inner


class TestBuildRsyncCommandFilters:
    def test_inline_filters(self) -> None:
        sync, config = two_volume_config(filters=["+ *.jpg", "- *.tmp"])

        cmd = build_rsync_command(sync, config, resolved_endpoints={})
        assert cmd == [
            "rsync",
            "-a",
            "--delete",
            "--delete-excluded",
            "--partial-dir=.rsync-partial",
            "--safe-links",
            "--filter=H .nbkp-*",
            "--filter=P .nbkp-*",
            *_HIDES_AT_ROOT,
            *_PROTECTS_AT_ROOT,
            *_HIDES_ANYWHERE,
            "--filter=+ *.jpg",
            "--filter=- *.tmp",
            "/mnt/src/",
            "/mnt/dst/",
        ]

    def test_filter_file(self) -> None:
        sync, config = two_volume_config(filter_file="/etc/nbkp/filters.rules")

        cmd = build_rsync_command(sync, config, resolved_endpoints={})
        assert cmd == [
            "rsync",
            "-a",
            "--delete",
            "--delete-excluded",
            "--partial-dir=.rsync-partial",
            "--safe-links",
            "--filter=H .nbkp-*",
            "--filter=P .nbkp-*",
            *_HIDES_AT_ROOT,
            *_PROTECTS_AT_ROOT,
            *_HIDES_ANYWHERE,
            "--filter=merge /etc/nbkp/filters.rules",
            "/mnt/src/",
            "/mnt/dst/",
        ]

    def test_filters_and_filter_file(self) -> None:
        sync, config = two_volume_config(
            filters=["+ *.jpg"],
            filter_file="/etc/nbkp/filters.rules",
        )

        cmd = build_rsync_command(sync, config, resolved_endpoints={})
        assert cmd == [
            "rsync",
            "-a",
            "--delete",
            "--delete-excluded",
            "--partial-dir=.rsync-partial",
            "--safe-links",
            "--filter=H .nbkp-*",
            "--filter=P .nbkp-*",
            *_HIDES_AT_ROOT,
            *_PROTECTS_AT_ROOT,
            *_HIDES_ANYWHERE,
            "--filter=+ *.jpg",
            "--filter=merge /etc/nbkp/filters.rules",
            "/mnt/src/",
            "/mnt/dst/",
        ]

    def test_dir_merge_filter(self) -> None:
        sync, config = two_volume_config(
            filters=[
                "dir-merge .rsync-filter",
                "- .rsync-filter",
                "merge /etc/nbkp/rules.txt",
            ],
        )

        cmd = build_rsync_command(sync, config, resolved_endpoints={})
        assert cmd == [
            "rsync",
            "-a",
            "--delete",
            "--delete-excluded",
            "--partial-dir=.rsync-partial",
            "--safe-links",
            "--filter=H .nbkp-*",
            "--filter=P .nbkp-*",
            *_HIDES_AT_ROOT,
            *_PROTECTS_AT_ROOT,
            *_HIDES_ANYWHERE,
            "--filter=dir-merge .rsync-filter",
            "--filter=- .rsync-filter",
            "--filter=merge /etc/nbkp/rules.txt",
            "/mnt/src/",
            "/mnt/dst/",
        ]

    def test_no_filters(self) -> None:
        sync, config = two_volume_config()

        cmd = build_rsync_command(sync, config, resolved_endpoints={})
        user_filters = [
            a
            for a in cmd
            if a.startswith("--filter=")
            and not a.startswith("--filter=P")
            and not a.startswith("--filter=H")
        ]
        assert user_filters == []


class TestBuildRsyncCommandOptions:
    def _simple_config(self) -> tuple[RsyncSyncConfig, Config]:
        return two_volume_config()

    def test_override_replaces_flags_but_keeps_sentinel_filters(self) -> None:
        sync, config = two_volume_config(
            rsync_options=RsyncOptions(
                default_options_override=["-a"],
                checksum=False,
            ),
        )

        cmd = build_rsync_command(sync, config, resolved_endpoints={})
        assert cmd == [
            "rsync",
            "-a",
            "--filter=H .nbkp-*",
            "--filter=P .nbkp-*",
            *_HIDES_AT_ROOT,
            *_PROTECTS_AT_ROOT,
            *_HIDES_ANYWHERE,
            "/mnt/src/",
            "/mnt/dst/",
        ]

    def test_extra_options(self) -> None:
        sync, config = two_volume_config(
            rsync_options=RsyncOptions(
                extra_options=["--bwlimit=1000"],
                checksum=False,
            ),
        )

        cmd = build_rsync_command(sync, config, resolved_endpoints={})
        assert cmd == [
            "rsync",
            "-a",
            "--delete",
            "--delete-excluded",
            "--partial-dir=.rsync-partial",
            "--safe-links",
            "--filter=H .nbkp-*",
            "--filter=P .nbkp-*",
            *_HIDES_AT_ROOT,
            *_PROTECTS_AT_ROOT,
            *_HIDES_ANYWHERE,
            "--bwlimit=1000",
            "/mnt/src/",
            "/mnt/dst/",
        ]

    def test_override_and_extra(self) -> None:
        sync, config = two_volume_config(
            rsync_options=RsyncOptions(
                default_options_override=["-a", "--delete"],
                extra_options=["--bwlimit=1000"],
                checksum=False,
            ),
        )

        cmd = build_rsync_command(sync, config, resolved_endpoints={})
        assert cmd == [
            "rsync",
            "-a",
            "--delete",
            "--filter=H .nbkp-*",
            "--filter=P .nbkp-*",
            *_HIDES_AT_ROOT,
            *_PROTECTS_AT_ROOT,
            *_HIDES_ANYWHERE,
            "--bwlimit=1000",
            "/mnt/src/",
            "/mnt/dst/",
        ]

    def test_checksum_default(self) -> None:
        # --checksum is opt-in: not emitted unless explicitly enabled.
        sync, config = self._simple_config()
        cmd = build_rsync_command(sync, config, resolved_endpoints={})
        assert "--checksum" not in cmd

    def test_checksum_enabled(self) -> None:
        sync, config = two_volume_config(rsync_options=RsyncOptions(checksum=True))
        cmd = build_rsync_command(sync, config, resolved_endpoints={})
        assert "--checksum" in cmd

    def test_checksum_disabled(self) -> None:
        sync, config = two_volume_config(rsync_options=RsyncOptions(checksum=False))
        cmd = build_rsync_command(sync, config, resolved_endpoints={})
        assert "--checksum" not in cmd

    def test_compress_enabled(self) -> None:
        sync, config = two_volume_config(rsync_options=RsyncOptions(compress=True))
        cmd = build_rsync_command(sync, config, resolved_endpoints={})
        assert "--compress" in cmd

    def test_compress_default(self) -> None:
        sync, config = self._simple_config()
        cmd = build_rsync_command(sync, config, resolved_endpoints={})
        assert "--compress" not in cmd


class TestBuildRsyncCommandProxyJump:
    def test_local_to_remote_with_proxy(self) -> None:
        sync, config = two_volume_config(
            dst=RemoteVolume(
                slug="dst",
                ssh_endpoint="nas-server",
                path="/backup",
            ),
            ssh_endpoints=[
                SshEndpoint(
                    slug="bastion",
                    host="bastion.example.com",
                    port=2222,
                    user="admin",
                ),
                SshEndpoint(
                    slug="nas-server",
                    host="nas.local",
                    port=5022,
                    user="backup",
                    key="~/.ssh/key",
                    proxy_jump="bastion",
                ),
            ],
        )
        resolved = resolve_all_endpoints(config)

        cmd = build_rsync_command(sync, config, resolved_endpoints=resolved)

        proxy_cmd = (
            "ssh -o ConnectTimeout=10 -o BatchMode=yes -o ServerAliveInterval=15"
            " -p 2222"
            " -W %h:%p admin@bastion.example.com"
        )
        quoted = shlex.quote(f"ProxyCommand={proxy_cmd}")
        assert cmd == [
            "rsync",
            "-a",
            "--delete",
            "--delete-excluded",
            "--partial-dir=.rsync-partial",
            "--safe-links",
            "--filter=H .nbkp-*",
            "--filter=P .nbkp-*",
            *_HIDES_AT_ROOT,
            *_PROTECTS_AT_ROOT,
            *_HIDES_ANYWHERE,
            "--protect-args",
            "-e",
            (
                "ssh -o ConnectTimeout=10 -o BatchMode=yes -o ServerAliveInterval=15"
                f" -p 5022 -o IdentitiesOnly=yes -i {_SSH_KEY}"
                f" -o {quoted}"
            ),
            "/mnt/src/",
            "backup@nas.local:/backup/",
        ]

    def test_remote_to_local_with_proxy(self) -> None:
        sync, config = two_volume_config(
            src=RemoteVolume(
                slug="src",
                ssh_endpoint="server",
                path="/data",
            ),
            ssh_endpoints=[
                SshEndpoint(
                    slug="bastion",
                    host="bastion.example.com",
                    user="admin",
                ),
                SshEndpoint(
                    slug="server",
                    host="server.internal",
                    user="backup",
                    proxy_jump="bastion",
                ),
            ],
        )
        resolved = resolve_all_endpoints(config)

        cmd = build_rsync_command(sync, config, resolved_endpoints=resolved)

        proxy_cmd = (
            "ssh -o ConnectTimeout=10 -o BatchMode=yes -o ServerAliveInterval=15"
            " -W %h:%p admin@bastion.example.com"
        )
        quoted = shlex.quote(f"ProxyCommand={proxy_cmd}")
        assert cmd == [
            "rsync",
            "-a",
            "--delete",
            "--delete-excluded",
            "--partial-dir=.rsync-partial",
            "--safe-links",
            "--filter=H .nbkp-*",
            "--filter=P .nbkp-*",
            *_HIDES_AT_ROOT,
            *_PROTECTS_AT_ROOT,
            *_HIDES_ANYWHERE,
            "--protect-args",
            "-e",
            (
                "ssh -o ConnectTimeout=10 -o BatchMode=yes"
                f" -o ServerAliveInterval=15 -o {quoted}"
            ),
            "backup@server.internal:/data/",
            "/mnt/dst/",
        ]


class TestBuildRsyncCommandMultiHopProxy:
    def test_local_to_remote_with_multi_hop_proxy(self) -> None:
        sync, config = two_volume_config(
            dst=RemoteVolume(
                slug="dst",
                ssh_endpoint="nas-server",
                path="/backup",
            ),
            ssh_endpoints=[
                SshEndpoint(
                    slug="bastion1",
                    host="bastion1.example.com",
                    user="admin",
                ),
                SshEndpoint(
                    slug="bastion2",
                    host="bastion2.example.com",
                    port=2222,
                ),
                SshEndpoint(
                    slug="nas-server",
                    host="nas.local",
                    port=5022,
                    user="backup",
                    key="~/.ssh/key",
                    proxy_jumps=["bastion1", "bastion2"],
                ),
            ],
        )
        resolved = resolve_all_endpoints(config)

        cmd = build_rsync_command(sync, config, resolved_endpoints=resolved)

        inner = (
            "ssh -o ConnectTimeout=10 -o BatchMode=yes -o ServerAliveInterval=15"
            " -W %%h:%%p admin@bastion1.example.com"
        )
        proxy_cmd = (
            "ssh -o ConnectTimeout=10 -o BatchMode=yes -o ServerAliveInterval=15"
            " -p 2222"
            f" -o {shlex.quote(f'ProxyCommand={inner}')}"
            " -W %h:%p bastion2.example.com"
        )
        quoted = shlex.quote(f"ProxyCommand={proxy_cmd}")
        assert cmd == [
            "rsync",
            "-a",
            "--delete",
            "--delete-excluded",
            "--partial-dir=.rsync-partial",
            "--safe-links",
            "--filter=H .nbkp-*",
            "--filter=P .nbkp-*",
            *_HIDES_AT_ROOT,
            *_PROTECTS_AT_ROOT,
            *_HIDES_ANYWHERE,
            "--protect-args",
            "-e",
            (
                "ssh -o ConnectTimeout=10 -o BatchMode=yes -o ServerAliveInterval=15"
                f" -p 5022 -o IdentitiesOnly=yes -i {_SSH_KEY}"
                f" -o {quoted}"
            ),
            "/mnt/src/",
            "backup@nas.local:/backup/",
        ]


class TestBuildRsyncCommandSpacesInPaths:
    def test_local_to_local_spaces(self) -> None:
        sync, config = two_volume_config(
            src=LocalVolume(slug="src", path="/mnt/my src"),
            dst=LocalVolume(slug="dst", path="/mnt/my dst"),
            src_subdir="my photos",
            dst_subdir="my backup",
        )

        cmd = build_rsync_command(sync, config, resolved_endpoints={})
        assert cmd == [
            "rsync",
            "-a",
            "--delete",
            "--delete-excluded",
            "--partial-dir=.rsync-partial",
            "--safe-links",
            "--filter=H .nbkp-*",
            "--filter=P .nbkp-*",
            *_HIDES_ANYWHERE,
            "/mnt/my src/my photos/",
            "/mnt/my dst/my backup/",
        ]


class TestBuildRsyncCommandProgress:
    def _simple_config(self) -> tuple[RsyncSyncConfig, Config]:
        return two_volume_config()

    def test_no_progress_flags_when_progress_omitted(self) -> None:
        sync, config = self._simple_config()
        cmd = build_rsync_command(sync, config, resolved_endpoints={})
        assert "-v" not in cmd
        assert "--progress" not in cmd
        assert "--info=progress2" not in cmd
        assert "--stats" not in cmd
        assert "--human-readable" not in cmd

    def test_no_progress_flags_when_progress_none(self) -> None:
        sync, config = self._simple_config()
        cmd = build_rsync_command(
            sync,
            config,
            progress=ProgressMode.NONE,
            resolved_endpoints={},
        )
        assert "-v" not in cmd
        assert "--progress" not in cmd
        assert "--info=progress2" not in cmd

    def test_progress_overall(self) -> None:
        sync, config = self._simple_config()
        cmd = build_rsync_command(
            sync,
            config,
            progress=ProgressMode.OVERALL,
            resolved_endpoints={},
        )
        assert "--info=progress2" in cmd
        assert "--stats" in cmd
        assert "--human-readable" in cmd
        assert "-v" not in cmd
        assert "--progress" not in cmd

    def test_progress_per_file(self) -> None:
        sync, config = self._simple_config()
        cmd = build_rsync_command(
            sync,
            config,
            progress=ProgressMode.PER_FILE,
            resolved_endpoints={},
        )
        assert "-v" in cmd
        assert "--progress" in cmd
        assert "--human-readable" in cmd
        assert "--info=progress2" not in cmd
        assert "--stats" not in cmd

    def test_progress_full(self) -> None:
        sync, config = self._simple_config()
        cmd = build_rsync_command(
            sync,
            config,
            progress=ProgressMode.FULL,
            resolved_endpoints={},
        )
        assert "-v" in cmd
        assert "--progress" in cmd
        assert "--info=progress2" in cmd
        assert "--stats" in cmd
        assert "--human-readable" in cmd


class TestSourceSnapshotPath:
    """When source has snapshots, rsync should read from latest/."""

    def test_local_to_local_btrfs_source(self) -> None:
        sync, config = two_volume_config(
            src_subdir="photos",
            src_snapshots=SnapshotsConfig(engine="btrfs"),
            dst_subdir="backup",
        )

        cmd = build_rsync_command(sync, config, resolved_endpoints={})
        assert cmd[-2] == "/mnt/src/photos/latest/"
        assert cmd[-1] == "/mnt/dst/backup/"

    def test_local_to_local_hard_link_source(self) -> None:
        sync, config = two_volume_config(
            src_snapshots=SnapshotsConfig(engine="hard-link"),
        )

        cmd = build_rsync_command(sync, config, resolved_endpoints={})
        assert cmd[-2] == "/mnt/src/latest/"
        assert cmd[-1] == "/mnt/dst/"

    def test_local_to_remote_btrfs_source(self) -> None:
        sync, config = two_volume_config(
            dst=RemoteVolume(slug="dst", ssh_endpoint="nas", path="/backup"),
            ssh_endpoints=[SshEndpoint(slug="nas", host="nas.local", user="backup")],
            src_subdir="data",
            src_snapshots=SnapshotsConfig(engine="btrfs"),
        )
        resolved = resolve_all_endpoints(config)

        cmd = build_rsync_command(sync, config, resolved_endpoints=resolved)
        assert cmd[-2] == "/mnt/src/data/latest/"
        assert cmd[-1] == "backup@nas.local:/backup/"

    def test_remote_to_local_hard_link_source(self) -> None:
        sync, config = two_volume_config(
            src=RemoteVolume(slug="src", ssh_endpoint="srv", path="/data"),
            ssh_endpoints=[SshEndpoint(slug="srv", host="srv.local", user="admin")],
            src_snapshots=SnapshotsConfig(engine="hard-link"),
        )
        resolved = resolve_all_endpoints(config)

        cmd = build_rsync_command(sync, config, resolved_endpoints=resolved)
        assert cmd[-2] == "admin@srv.local:/data/latest/"
        assert cmd[-1] == "/mnt/dst/"

    def test_no_snapshots_source_unchanged(self) -> None:
        sync, config = two_volume_config(src_subdir="photos")

        cmd = build_rsync_command(sync, config, resolved_endpoints={})
        assert cmd[-2] == "/mnt/src/photos/"
        assert cmd[-1] == "/mnt/dst/"

    def test_remote_to_remote_same_server_btrfs_source(self) -> None:
        sync, config = two_volume_config(
            src=RemoteVolume(slug="src", ssh_endpoint="nas", path="/data/src"),
            dst=RemoteVolume(slug="dst", ssh_endpoint="nas", path="/data/dst"),
            ssh_endpoints=[
                SshEndpoint(
                    slug="nas",
                    host="nas.local",
                    user="backup",
                ),
            ],
            src_subdir="photos",
            src_snapshots=SnapshotsConfig(engine="btrfs"),
        )
        resolved = resolve_all_endpoints(config)

        cmd = build_rsync_command(sync, config, resolved_endpoints=resolved)
        inner = cmd[-1]
        assert "/data/src/photos/latest/" in inner
        assert "/data/dst/" in inner

    def test_remote_to_remote_keeps_tilde_paths_expandable(self) -> None:
        sync, config = two_volume_config(
            src=RemoteVolume(slug="src", ssh_endpoint="nas", path="~/src"),
            dst=RemoteVolume(slug="dst", ssh_endpoint="nas", path="~/dst"),
            ssh_endpoints=[SshEndpoint(slug="nas", host="nas.local", user="backup")],
        )
        resolved = resolve_all_endpoints(config)

        inner = build_rsync_command(sync, config, resolved_endpoints=resolved)[-1]
        assert " ~/src/ ~/dst" in inner
        assert "'~" not in inner


def _one_remote_side(
    src_path: str,
    dst_path: str,
    *,
    remote: str,
) -> tuple[RsyncSyncConfig, Config]:
    def volume(side: str, path: str) -> Volume:
        if side == remote:
            return RemoteVolume(slug=side, ssh_endpoint="nas", path=path)
        return LocalVolume(slug=side, path=path)

    return two_volume_config(
        src=volume("src", src_path),
        dst=volume("dst", dst_path),
        ssh_endpoints=[SshEndpoint(slug="nas", host="nas.local", user="backup")],
    )


class TestBuildRsyncCommandProtectArgs:
    """Remote paths reach the remote rsync unparsed by its shell."""

    def test_remote_destination_path_is_sent_unquoted(self) -> None:
        """Regression: rsync before 3.2.4 split a remote path on its spaces."""
        sync, config = _one_remote_side("/mnt/src", "/backup/my photos", remote="dst")

        cmd = build_rsync_command(
            sync,
            config,
            resolved_endpoints=resolve_all_endpoints(config),
        )

        assert "--protect-args" in cmd
        assert cmd[-1] == "backup@nas.local:/backup/my photos/"

    def test_remote_source_path_is_sent_unquoted(self) -> None:
        sync, config = _one_remote_side("/data/a b;c", "/mnt/dst", remote="src")

        cmd = build_rsync_command(
            sync,
            config,
            resolved_endpoints=resolve_all_endpoints(config),
        )

        assert "--protect-args" in cmd
        assert cmd[-2] == "backup@nas.local:/data/a b;c/"

    def test_tilde_path_becomes_relative_to_the_home_directory(self) -> None:
        """No shell expands ``~`` once arguments are protected."""
        sync, config = _one_remote_side("/mnt/src", "~/backups", remote="dst")

        cmd = build_rsync_command(
            sync,
            config,
            resolved_endpoints=resolve_all_endpoints(config),
        )

        assert cmd[-1] == "backup@nas.local:backups/"

    def test_bare_tilde_path_becomes_the_home_directory(self) -> None:
        sync, config = _one_remote_side("~", "/mnt/dst", remote="src")

        cmd = build_rsync_command(
            sync,
            config,
            resolved_endpoints=resolve_all_endpoints(config),
        )

        assert cmd[-2] == "backup@nas.local:./"

    def test_local_to_local_does_not_protect_args(self) -> None:
        sync, config = _local_sync()

        assert "--protect-args" not in build_rsync_command(
            sync,
            config,
            resolved_endpoints={},
        )


class TestDestSuffix:
    def test_destination_is_the_endpoint_when_no_suffix(self) -> None:
        sync, config = two_volume_config()

        cmd = build_rsync_command(sync, config, resolved_endpoints={})
        assert cmd[-1] == "/mnt/dst/"

    def test_destination_suffixed_with_latest_when_given(self) -> None:
        sync, config = two_volume_config()

        cmd = build_rsync_command(
            sync,
            config,
            dest_suffix="latest",
            resolved_endpoints={},
        )
        assert cmd[-1] == "/mnt/dst/latest/"

    def test_destination_suffixed_with_snapshot_when_given(self) -> None:
        dst = LocalVolume(slug="dst", path="/mnt/dst")
        sync, config = two_volume_config(dst=dst)

        _now = datetime(2026, 2, 21, 12, 0, 0, tzinfo=UTC)
        _ts = create_snapshot_timestamp(_now, dst, "linux")
        cmd = build_rsync_command(
            sync,
            config,
            dest_suffix=f"snapshots/{_ts.name}",
            resolved_endpoints={},
        )
        assert cmd[-1] == f"/mnt/dst/snapshots/{_ts.name}/"

    def test_local_to_remote(self) -> None:
        sync, config = two_volume_config(
            dst=RemoteVolume(slug="dst", ssh_endpoint="nas", path="/backup"),
            ssh_endpoints=[SshEndpoint(slug="nas", host="nas.local", user="backup")],
        )
        resolved = resolve_all_endpoints(config)

        cmd = build_rsync_command(
            sync,
            config,
            resolved_endpoints=resolved,
            dest_suffix="snapshots/T1",
        )
        assert cmd[-1] == "backup@nas.local:/backup/snapshots/T1/"

    def test_remote_to_local(self) -> None:
        sync, config = two_volume_config(
            src=RemoteVolume(slug="src", ssh_endpoint="srv", path="/data"),
            ssh_endpoints=[SshEndpoint(slug="srv", host="srv.local", user="admin")],
        )
        resolved = resolve_all_endpoints(config)

        cmd = build_rsync_command(
            sync,
            config,
            resolved_endpoints=resolved,
            dest_suffix="snapshots/T1",
        )
        assert cmd[-1] == "/mnt/dst/snapshots/T1/"


def _local_sync() -> tuple[RsyncSyncConfig, Config]:
    return two_volume_config(
        src=LocalVolume(slug="src", path="/src"),
        dst=LocalVolume(slug="dst", path="/dst"),
    )


class _RecordingProcessRunner:
    def __init__(self) -> None:
        self.calls: list[
            tuple[list[str], Callable[[str], None] | None, StopMethod]
        ] = []

    def __call__(
        self,
        cmd: list[str],
        on_output: Callable[[str], None] | None,
        *,
        stop: StopMethod,
        secrets: Secrets = NO_SECRETS,  # noqa: ARG002 -- ProcessRunner's
        files: SentFiles = NO_FILES,  # noqa: ARG002 -- likewise
    ) -> subprocess.CompletedProcess[str]:
        self.calls.append((cmd, on_output, stop))
        return completed(stdout="done")


class TestRunRsync:
    def test_runs_the_built_command(self) -> None:
        sync, config = _local_sync()
        run_process = _RecordingProcessRunner()

        result = run_rsync(
            sync,
            config,
            dry_run=True,
            run_process=run_process,
            resolved_endpoints={},
        )

        assert result.stdout == "done"
        assert run_process.calls == [
            (
                build_rsync_command(sync, config, dry_run=True, resolved_endpoints={}),
                None,
                StopMethod.SIGNAL,
            ),
        ]

    def test_stops_rsync_on_a_remote_host_through_its_input(self) -> None:
        """
        Regression: interrupting a remote-to-remote sync left rsync running.

        Only ssh was killed, and rsync went on writing on the host.
        """
        sync, config = two_volume_config(
            src=RemoteVolume(slug="src", ssh_endpoint="nas", path="/src"),
            dst=RemoteVolume(slug="dst", ssh_endpoint="nas", path="/dst"),
            ssh_endpoints=[SshEndpoint(slug="nas", host="nas.local")],
        )
        resolved = resolve_all_endpoints(config)
        run_process = _RecordingProcessRunner()

        run_rsync(sync, config, run_process=run_process, resolved_endpoints=resolved)

        [(cmd, _, stop)] = run_process.calls
        *ssh, unwrapped = build_rsync_command(sync, config, resolved_endpoints=resolved)
        assert cmd == [*ssh, stoppable_remote_command(shlex.split(unwrapped))]
        assert stop is StopMethod.END_OF_INPUT

    def test_hands_the_output_callback_to_the_process(self) -> None:
        sync, config = _local_sync()
        run_process = _RecordingProcessRunner()

        def on_output(chunk: str) -> None:
            pass

        run_rsync(
            sync,
            config,
            on_output=on_output,
            run_process=run_process,
            resolved_endpoints={},
        )

        [(_, forwarded, _)] = run_process.calls
        assert forwarded is on_output
