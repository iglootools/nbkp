"""
E2E sync tests — an SSH server with rsync + btrfs, behind a bastion.

Each test chains syncs across a whole topology, on the hosts of the runtime
``NBKP_TEST_RUNTIME`` selects. See ``docs/test-runtimes.md``.
"""
