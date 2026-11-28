"""
Classification of SSH/transport exceptions.

Remote commands go through Fabric/Paramiko, which signal a failed connection
with a variety of exception types.  Callers that turn a connection failure
into a *status* (``UNREACHABLE``, a failed ``MountResult``) must catch only
these — a bare ``except Exception`` would also swallow programming errors
and misreport them as an unreachable host.

Authentication and host-key failures are split out: the host answered, but
refused us.  That is a configuration problem the operator has to fix, not
the transient "drive/host not around right now" condition that ``UNREACHABLE``
models, so preflight reports it as a separate, non-inactive error.
"""

from functools import cache

lazy import paramiko

lazy from nbkp.remote.connection_lost import ConnectionLostError
lazy from nbkp.remote.hostkeys import UnknownHostKeyError


@cache
def ssh_auth_errors() -> tuple[type[BaseException], ...]:
    """
    Return the exceptions raised when the host refused the connection.

    The host was reached but refused it (bad key, unknown or changed host key).
    Subclasses of ``paramiko.SSHException``: catch these first.
    """
    return (
        paramiko.AuthenticationException,
        paramiko.BadHostKeyException,
        UnknownHostKeyError,
    )


@cache
def ssh_connection_errors() -> tuple[type[BaseException], ...]:
    """Everything that means "the command could not be run on the host"."""
    return (
        OSError,  # socket timeouts, DNS (gaierror), refused, NoValidConnectionsError
        EOFError,  # server closed the connection during the handshake
        paramiko.SSHException,  # protocol errors, includes ssh_auth_errors()
    )


def is_connection_lost(error: BaseException) -> bool:
    """
    Return whether *error* is a connection that dropped after its command started.

    The command's outcome is unknown: it may or may not have done its work. Only
    raised once a connection is up, so Fabric is already loaded when it is checked.
    """
    return isinstance(error, ConnectionLostError)


def is_auth_error(error: BaseException) -> bool:
    """Return whether *error* means the host was reached but refused us."""
    return isinstance(error, ssh_auth_errors())


def describe_error(error: BaseException) -> str:
    """First non-blank line of the exception message, or its type name."""
    return next(
        (line.strip() for line in str(error).splitlines() if line.strip()),
        type(error).__name__,
    )
