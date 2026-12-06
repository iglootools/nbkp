"""
Hold the run lock (:mod:`nbkp.runlock`) for a command, or exit when it cannot.

What the lock protects, and where it lives, is defined in :mod:`nbkp.runlock`;
this module exits, through :func:`~.errors.exit_on_error`, when another holds it.
"""

from collections.abc import Generator
from contextlib import ExitStack, contextmanager
from pathlib import Path

from nbkp.cliwiring.errors import exit_on_error
from nbkp.cliwiring.output_format import OutputFormat
from nbkp.runlock import RunLockError, RunLockFn


@contextmanager
def run_lock_or_exit(
    lock: RunLockFn,
    path: Path,
    output: OutputFormat,
    *,
    needed: bool = True,
    only_mounting: bool = False,
) -> Generator[None]:
    """
    Hold *lock* at *path*, when *needed*, for the block.

    Exit 1 before the block starts when another command holds it. *only_mounting*
    says the command needs the lock only to mount, so the message also says that
    ``--no-mount`` lets it run alongside the other command.

    *lock* and *path* are the runtime's :attr:`~.runtime.Runtime.run_lock`
    and :meth:`~.runtime.Runtime.run_lock_path`; they are passed in because
    the runtime module imports this one.
    """
    with ExitStack() as stack:
        if needed:
            try:
                stack.enter_context(lock(path))
            except RunLockError as e:
                exit_on_error(e, output, only_mounting=only_mounting)
        yield
