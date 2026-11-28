"""
Backup orchestration: the commands that act on backups once preflight has run.

* :mod:`.pipeline` — :func:`~.pipeline.run_backup`, the whole pipeline in one place
  (run lock, passphrase prefetch, mount, preflight, syncs, umount), its
  preflight-then-syncs half, and how a run's results are judged
* :mod:`.output` — how a run's outcome is rendered
* :mod:`.cli` — the ``nbkp run`` command, which calls ``run_backup`` with a live
  display and renders its outcome
"""
