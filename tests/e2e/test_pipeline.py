"""
Integration test: end-to-end chain sync pipeline.

Verifies data propagates through a 6-hop chain using all
supported sync variants and snapshot modes, with bastion SSH
for all remote access.  The btrfs snapshot volume lives on a
LUKS-encrypted filesystem to exercise encrypted volume I/O
end-to-end.

Chain topology (6 hops)::

  step-1  local → local            (HL snapshots dest)
  step-2  local → remote           (bare dest, via bastion)
  step-3  remote → remote          (btrfs snapshots dest, same server)
  step-4  remote → remote          (bare dest on btrfs, same server)
          in-place snapshot        (btrfs, of what step-4 wrote)
  step-5  remote → remote          (HL snapshots dest, same server)
  step-6  remote → local           (bare dest, via bastion)

Covered scenarios:

- All four sync direction combinations (local→local, local→remote,
  remote→remote same-server, remote→local)
- Both snapshot modes (hard-link and btrfs) as source and destination
- In-place snapshots of a folder that one sync writes and the next one reads
- Bastion/proxy-jump SSH for all remote access
- LUKS-encrypted btrfs volume via ``managed_mount`` lifecycle
- Rsync filter exclusion (``excluded/`` absent from all destinations)
- Topological ordering of dependent syncs
- Failure propagation (skipped upstream → cancelled downstream)
- Sentinel preservation across syncs
"""

import sys
from datetime import UTC, datetime
from pathlib import Path

from pydantic import SecretStr

from nbkp.backup.pipeline import check_and_run, fatal_sync_errors
from nbkp.config import (
    SshEndpoint,
    SyncSlug,
)
from nbkp.disks.session import managed_mount
from nbkp.lockfile import LOCK_FILE
from nbkp.policy import Strictness
from nbkp.remote.resolution import resolve_all_endpoints
from nbkp.remote.testkit.constants import REMOTE_BACKUP_PATH
from nbkp.sync import RunOptions
from nbkp.sync.results import SyncFailureKind, SyncOutcome
from nbkp.sync.testkit.seed import build_chain_config
from tests._storage_fixtures import LUKS_PASSPHRASE, ssh_exec
from tests.e2e._pipeline_helpers import (
    assert_chain_results,
    setup_chain,
)

_SNAPSHOT_SYNC = SyncSlug("snapshot-ep-stage-remote-btrfs-bare")
"""Takes the in-place snapshot of what step-4 writes and step-5 reads."""


class TestChainSync:
    def test_data_propagates_through_chain(
        self,
        tmp_path: Path,
        storage_endpoint: SshEndpoint,
        bastion_endpoint: SshEndpoint,
        proxied_ssh_endpoint: SshEndpoint,
        luks_uuid: str,
    ) -> None:
        """
        Data seeded in src-local-bare reaches dst-local-bare through the chain.

        The chain has btrfs volumes on a LUKS-encrypted filesystem.
        """
        config = build_chain_config(
            tmp_path,
            bastion_endpoint,
            proxied_ssh_endpoint,
            luks_uuid=luks_uuid,
        ).with_in_place_snapshots()
        resolved = resolve_all_endpoints(config)

        with managed_mount(config, resolved, lambda _: SecretStr(LUKS_PASSPHRASE)) as (
            _resolved_config,
            mount_observations,
        ):
            src = setup_chain(config, tmp_path, resolved)

            pipeline = check_and_run(
                config,
                RunOptions(
                    clock=lambda: datetime.now(UTC),
                    platform=sys.platform,
                    strictness=Strictness.IGNORE_NONE,
                    resolved_endpoints=resolved,
                ),
                mount_observations=mount_observations,
                lock_file=tmp_path / LOCK_FILE,
            )
            assert not pipeline.has_preflight_errors, {
                slug: [e.value for e in s.errors]
                for slug, s in pipeline.preflight.sync_statuses.items()
                if s.errors
            }
            for r in pipeline.results:
                assert r.success, f"{r.sync_slug}: {r.failure} {r.snapshot_failure}"

            slugs = [r.sync_slug for r in pipeline.results]
            assert slugs == [
                "step-1",
                "step-2",
                "step-3",
                "step-4",
                _SNAPSHOT_SYNC,
                "step-5",
                "step-6",
            ]

            assert_chain_results(src, tmp_path, config, storage_endpoint, resolved)

    def test_failure_cancels_downstream_syncs(
        self,
        tmp_path: Path,
        storage_endpoint: SshEndpoint,
        bastion_endpoint: SshEndpoint,
        proxied_ssh_endpoint: SshEndpoint,
        luks_uuid: str,
    ) -> None:
        """
        A skipped (inactive) upstream sync cancels every transitive downstream sync.

        The cancellation travels by failure propagation.
        """
        config = build_chain_config(
            tmp_path,
            bastion_endpoint,
            proxied_ssh_endpoint,
            luks_uuid=luks_uuid,
        ).with_in_place_snapshots()
        resolved = resolve_all_endpoints(config)

        with managed_mount(config, resolved, lambda _: SecretStr(LUKS_PASSPHRASE)) as (
            _resolved_config,
            mount_observations,
        ):
            setup_chain(config, tmp_path, resolved)

            # Without the .nbkp-vol sentinel on the volume of its destination
            # (stage-remote-bare), step-2 is inactive.
            ssh_exec(
                storage_endpoint,
                f"rm -f {REMOTE_BACKUP_PATH}/bare/.nbkp-vol",
            )

            # IGNORE_INACTIVE, so the missing sentinel causes skips rather than
            # a hard preflight failure.
            pipeline = check_and_run(
                config,
                RunOptions(
                    clock=lambda: datetime.now(UTC),
                    platform=sys.platform,
                    strictness=Strictness.IGNORE_INACTIVE,
                    resolved_endpoints=resolved,
                ),
                mount_observations=mount_observations,
                lock_file=tmp_path / LOCK_FILE,
            )
            # Only the expected-inactive skips are tolerated: any other
            # preflight error aborts the run before a sync starts.
            assert not pipeline.has_preflight_errors, fatal_sync_errors(
                pipeline.preflight.sync_statuses,
                Strictness.IGNORE_INACTIVE,
            )

            results_by_slug = {r.sync_slug: r for r in pipeline.results}

            # step-1 (local->local) has no dependency on step-2
            assert results_by_slug[SyncSlug("step-1")].success is True

            # step-2 is skipped: the sentinel of its destination volume is missing
            assert results_by_slug[SyncSlug("step-2")].outcome == SyncOutcome.SKIPPED

            # step-3 through step-6 are cancelled because they depend
            # transitively on step-2 through the chain
            assert results_by_slug[SyncSlug("step-3")].outcome == SyncOutcome.CANCELLED
            assert results_by_slug[SyncSlug("step-4")].outcome == SyncOutcome.CANCELLED
            assert results_by_slug[_SNAPSHOT_SYNC].outcome == SyncOutcome.CANCELLED
            assert results_by_slug[SyncSlug("step-5")].outcome == SyncOutcome.CANCELLED
            assert results_by_slug[SyncSlug("step-6")].outcome == SyncOutcome.CANCELLED

            # The cancellations stem from an expected-inactive upstream, so
            # under ignore-inactive they do not fail the run.
            assert (
                results_by_slug[SyncSlug("step-2")].failure == SyncFailureKind.INACTIVE
            )
            assert results_by_slug[SyncSlug("step-3")].failure == (
                SyncFailureKind.UPSTREAM_SKIPPED
            )
            assert results_by_slug[SyncSlug("step-3")].cancelled_by == "step-2"
            assert not pipeline.has_sync_failures
