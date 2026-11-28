"""
Snapshot operations: the btrfs and hard-link backends and their shared helpers.

A toolkit of independent modules, imported by module rather than through this
package: :mod:`.common` (listing, ``latest``, the shared steps), :mod:`.btrfs`
and :mod:`.hardlinks` (each backend), :mod:`.errors` (what a failed operation
raises). The ``snapshots show`` and ``snapshots prune`` commands built on them are
in :mod:`nbkp.backup`.
"""
