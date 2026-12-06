"""The text for the SSH problems nbkp reports at the edge."""

from nbkp.remote.resolution import SshConfigError, SshConfigErrorKind


def format_ssh_config_problem(error: SshConfigError) -> str:
    """Return what is wrong with the SSH config value *error* names."""
    match error.kind:
        case SshConfigErrorKind.INVALID_PORT:
            return f"Port {error.value!r} for host '{error.host}' is not a number"
