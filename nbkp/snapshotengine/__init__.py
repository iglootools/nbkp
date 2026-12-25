"""
The engines that keep a destination's snapshots, one package per mechanism.

A toolkit of independent modules, imported by module rather than through this
package: :mod:`.common` (listing, ``latest``, retention), :mod:`.errors` (what a
failed operation raises), an engine per package, and :mod:`.engines`, which picks
one. The ``snapshots show`` and ``snapshots prune`` commands built on them are in
:mod:`nbkp.backup`.
"""
