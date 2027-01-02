"""Using a service by hand, with the setup that nbkp has for it."""

from nbkp.services.environment import (
    SERVICE_VARIABLES,
    Secret,
    SecretCommand,
    Variables,
    build_variables,
    credential_ids_in,
    find_only_host,
    find_repository,
    previous_variables,
    resolve_variables,
    without_previous,
)
from nbkp.services.shell import (
    Shell,
    find_shell,
    render_setup,
    render_undo,
)

__all__ = [
    "SERVICE_VARIABLES",
    "Secret",
    "SecretCommand",
    "Shell",
    "Variables",
    "build_variables",
    "credential_ids_in",
    "find_only_host",
    "find_repository",
    "find_shell",
    "previous_variables",
    "render_setup",
    "render_undo",
    "resolve_variables",
    "without_previous",
]
