"""
The error for a connection that dropped while a remote command ran.

In a module of its own so that :mod:`nbkp.remote.errors` can recognise it, loading
Paramiko only when one is checked, without importing :mod:`nbkp.remote.fabricssh`,
which imports ``errors`` in turn.
"""

import paramiko


class ConnectionLostError(paramiko.SSHException):
    """
    The connection dropped after the command started, so its outcome is unknown.

    A ``paramiko.SSHException``, so :func:`~nbkp.remote.errors.ssh_connection_errors`
    classifies it as an unreachable host, as for a connection that failed to open.
    """

    def __init__(self) -> None:
        """Build the error; it carries no fields, only what happened."""
        super().__init__("connection lost before the command exited")
