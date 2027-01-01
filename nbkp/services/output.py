"""What the ``services`` commands say to the person who runs them."""

import shlex

from nbkp.config import DatabaseService, Service, ServiceSlug, SshEndpointSlug
from nbkp.services.shell import Shell

UNKNOWN_SHELL = (
    "could not tell your shell from $SHELL. Name it with --shell bash, zsh or fish."
)
NOTHING_TO_UNDO = "nbkp has set nothing in this terminal."
NO_SERVICE = "name a service, or give --unset."


def format_remote_only(slug: ServiceSlug, host: SshEndpointSlug) -> str:
    """Return why a service that only the syncs of *host* use cannot be used here."""
    return (
        f"service '{slug}' is set up for the syncs that run on {host}, and would not"
        f" lead to the same place from here. Run its tool there, over SSH."
    )


def format_not_started(command: str, error: OSError) -> str:
    """Return why *command* could not be started."""
    return f"could not start {command}: {error.strerror or error}"


def format_eval_hint(shell: Shell, command: str) -> str:
    """Return how to have *shell* evaluate what *command* just printed."""
    evaluate = f"{command} | source" if shell is Shell.FISH else f'eval "$({command})"'
    return f"Nothing is set yet. To set up this terminal, run: {evaluate}"


def format_options_note(service: Service) -> str | None:
    """Return the options that a tool of *service* takes from nowhere else."""
    if not isinstance(service, DatabaseService) or service.type == "postgresql":
        return None
    options = [
        f"--{name}={value}"
        for name, value in (
            ("host", service.host),
            ("port", service.port),
            ("user", service.user),
        )
        if value is not None
    ]
    return (
        f"{service.type} only takes its password from the environment. Add to its"
        f" commands: {shlex.join(options)}"
        if options
        else None
    )
