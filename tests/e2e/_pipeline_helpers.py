"""Shared helpers for chain sync tests (run vs sh)."""

from pathlib import Path

from nbkp.config import (
    DEFAULT_IN_PLACE_SNAPSHOTS_DIR,
    Config,
    RemoteVolume,
    SshEndpoint,
    SyncSlug,
    Volume,
    VolumeSlug,
)
from nbkp.preflight.snapshot_checks import check_btrfs_subvolume
from nbkp.remote.dispatch import run_on_volume
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.remote.probes import check_directory_exists, read_symlink
from nbkp.remote.resolution import resolve_all_endpoints
from nbkp.remote.testkit.constants import REMOTE_BACKUP_PATH
from nbkp.sync.testkit.seed import (
    build_chain_config,
    create_seed_sentinels,
    seed_volume,
)
from tests._storage_fixtures import assert_sentinels_after_sync
from tests.fixtures.config import rsync_sync

# Re-export so test modules can import from here
__all__ = ["build_chain_config"]


def _is_btrfs_readonly(
    volume: Volume,
    path: str,
    resolved_endpoints: ResolvedEndpoints,
) -> bool:
    result = run_on_volume(
        ["btrfs", "property", "get", path, "ro"],
        volume,
        resolved_endpoints,
    )
    return result.returncode == 0 and "ro=true" in result.stdout


def _same_data(
    volume: Volume,
    path_a: str,
    path_b: str,
    resolved_endpoints: ResolvedEndpoints,
) -> bool:
    """Return whether two directories of *volume* hold the same, nbkp's own aside."""
    result = run_on_volume(
        ["diff", "-r", "-x", ".nbkp-*", path_a, path_b],
        volume,
        resolved_endpoints,
    )
    return result.returncode == 0


def setup_chain(
    config: Config,
    tmp_path: Path,
    resolved: ResolvedEndpoints | None = None,
) -> Path:
    """
    Set up the chain: sentinels, seed data.

    Btrfs snapshot infrastructure (``staging/`` subvolume,
    ``snapshots/`` directory, ``latest`` symlink) is created
    by ``create_seed_sentinels``, and so is the subvolume that
    btrfs takes in-place snapshots of.

    Remote sentinels are created over each volume's *own* resolved endpoint
    (via ``run_on_volume``, which follows any bastion proxy) rather than a
    single direct connection.  This matters for mount-managed volumes: udisks
    mounts them over their endpoint, and that mount is only visible to
    sessions on the same connection — creating the ``.nbkp-vol`` sentinel over
    a different (direct) connection would land on the bare, unmounted dir.

    Returns the source directory path.
    """
    endpoints = resolved if resolved is not None else resolve_all_endpoints(config)

    def _run_remote(vol: RemoteVolume, command: list[str]) -> None:
        run_on_volume(command, vol, endpoints)

    create_seed_sentinels(config, remote_exec=_run_remote)

    src_vol = config.volumes[VolumeSlug("src-local-bare")]
    seed_volume(src_vol)

    return tmp_path / "src-local-bare"


def assert_trees_equal(
    expected: Path,
    actual: Path,
    *,
    exclude_dirs: set[str] | None = None,
) -> None:
    """
    Assert two directory trees have identical structure and content.

    Files under *exclude_dirs* (relative dir names) are skipped in
    the expected tree — they should NOT appear in the actual tree.
    """
    _exclude = exclude_dirs or set()

    def _is_excluded(p: Path, root: Path) -> bool:
        return any(part in _exclude for part in p.relative_to(root).parts)

    expected_files = {
        p.relative_to(expected): p
        for p in sorted(expected.rglob("*"))
        if p.is_file()
        and not p.name.startswith(".nbkp-")
        and not _is_excluded(p, expected)
    }
    actual_files = {
        p.relative_to(actual): p
        for p in sorted(actual.rglob("*"))
        if p.is_file() and not p.name.startswith(".nbkp-")
    }
    assert set(expected_files) == set(actual_files), (
        f"tree mismatch:\n"
        f"  missing: {set(expected_files) - set(actual_files)}\n"
        f"  extra:   {set(actual_files) - set(expected_files)}"
    )
    for rel, exp_path in expected_files.items():
        assert actual_files[rel].read_bytes() == exp_path.read_bytes(), (
            f"content mismatch: {rel}"
        )


def _assert_in_place_snapshot(config: Config, resolved: ResolvedEndpoints) -> None:
    """Assert that ``latest`` is a read-only snapshot of what step-4 wrote."""
    volume = config.volumes[VolumeSlug("stage-remote-btrfs-bare")]
    directory = f"{volume.path}/{DEFAULT_IN_PLACE_SNAPSHOTS_DIR}"
    target = read_symlink(volume, f"{directory}/latest", resolved)
    assert target is not None, "in-place latest symlink missing"
    assert "snapshots/" in target
    latest = f"{directory}/{target}"
    assert _is_btrfs_readonly(volume, latest, resolved), (
        f"in-place snapshot is not read-only: {latest}"
    )
    assert _same_data(volume, str(volume.path), latest, resolved)


def assert_chain_results(
    src: Path,
    tmp_path: Path,
    config: Config,
    storage_endpoint: SshEndpoint,
    resolved: ResolvedEndpoints,
) -> None:
    """
    Shared assertions for chain sync results.

    Verifies:
    - Final destination matches source (minus excluded/)
    - Snapshot artifacts on intermediate volumes, in-place ones included
    - Sentinel handling on final destination
    """
    btrfs_vol = config.volumes[VolumeSlug("stage-remote-btrfs-snapshots")]
    hl_vol = config.volumes[VolumeSlug("stage-remote-hl-snapshots")]

    dst = tmp_path / "dst-local-bare"

    assert_trees_equal(src, dst, exclude_dirs={"excluded"})
    assert (src / "excluded").is_dir()
    assert not (dst / "excluded").exists()

    # HL dest (step-1): latest symlink on local-hl
    local_hl = tmp_path / "stage-local-hl-snapshots"
    assert (local_hl / "latest").is_symlink()
    local_hl_target = (local_hl / "latest").resolve()
    assert local_hl_target.is_dir(), (
        f"local-hl latest target is not a directory: {local_hl_target}"
    )
    assert_trees_equal(src, local_hl / "latest", exclude_dirs={"excluded"})

    # Btrfs dest (step-3): snapshot + latest symlink
    btrfs_link_target = read_symlink(
        btrfs_vol,
        f"{btrfs_vol.path}/latest",
        resolved,
    )
    assert btrfs_link_target is not None, "btrfs latest symlink missing"
    assert "snapshots/" in btrfs_link_target

    btrfs_latest_abs = f"{btrfs_vol.path}/{btrfs_link_target}"
    assert check_directory_exists(btrfs_vol, btrfs_latest_abs, resolved), (
        f"btrfs latest target is not a directory: {btrfs_latest_abs}"
    )
    # The link target is already relative to the volume path, which is what
    # check_btrfs_subvolume expects.
    btrfs_snapshot_subdir = btrfs_link_target
    assert check_btrfs_subvolume(btrfs_vol, btrfs_snapshot_subdir, resolved), (
        f"btrfs latest target is not a subvolume: {btrfs_latest_abs}"
    )
    assert _is_btrfs_readonly(btrfs_vol, btrfs_latest_abs, resolved), (
        f"btrfs snapshot is not read-only: {btrfs_latest_abs}"
    )

    _assert_in_place_snapshot(config, resolved)

    # HL dest (step-5): latest symlink on remote-hl
    hl_link_target = read_symlink(
        hl_vol,
        f"{REMOTE_BACKUP_PATH}/hl/latest",
        resolved,
    )
    assert hl_link_target is not None, "remote-hl latest symlink missing"
    assert "snapshots/" in hl_link_target
    hl_latest_abs = f"{REMOTE_BACKUP_PATH}/hl/{hl_link_target}"
    assert check_directory_exists(hl_vol, hl_latest_abs, resolved), (
        f"remote-hl latest target is not a directory: {hl_latest_abs}"
    )

    step6 = rsync_sync(config, SyncSlug("step-6"))
    assert_sentinels_after_sync(step6, config, storage_endpoint)
