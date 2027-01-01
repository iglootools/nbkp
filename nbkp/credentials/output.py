"""
Rendering of credentials for the user.

The sentences that say what to do about a missing one, and why none is shown on a
terminal, and ``credentials keyring-status``'s table and JSON.
"""

import shlex
from typing import Any

from rich.table import Table
from rich.text import Text

from nbkp.config import Config
from nbkp.credentials import (
    CredentialError,
    CredentialErrorKind,
    CredentialPrefetch,
    collect_credential_uses,
    is_prefetchable,
)
from nbkp.policy import Severity
from nbkp.theme import severity_style, severity_symbol

TERMINAL_REFUSED = (
    "the secret would stay on the screen. This command is for a program to read it."
)
"""Why ``credentials get`` refuses to print to a terminal."""


def credential_error_message(e: CredentialError) -> str:
    """Render why a credential could not be retrieved, and how to fix it."""
    instead = (
        f" Or set {' or '.join(e.fallback.variables)} in the environment,"
        f" or sign in with: {shlex.join(e.fallback.sign_in)}"
        if e.fallback is not None
        else ""
    )
    return f"{_provider_error_message(e)}{instead}"


def _provider_error_message(e: CredentialError) -> str:
    command = e.command or []
    match e.kind:
        case CredentialErrorKind.NOT_INSTALLED:
            return (
                "keyring package not installed."
                " Install with: uv tool install 'nbkp[keyring]'"
                " (quotes required — the shell would glob the extra otherwise),"
                " or switch to another credential-provider."
            )
        case CredentialErrorKind.BACKEND_UNAVAILABLE:
            return (
                f"Keyring backend unavailable for id '{e.credential_id}':"
                f" {e.detail}. Unlock the keyring, configure a backend,"
                " or switch to another credential-provider."
            )
        case CredentialErrorKind.NOT_FOUND:
            return (
                f"No secret found in keyring for id '{e.credential_id}'."
                f" Store it with: keyring set nbkp {shlex.quote(e.credential_id or '')}"
                " (the keyring command is not part of nbkp's install:"
                " uv tool install keyring)"
            )
        case CredentialErrorKind.ENV_UNSET:
            return (
                f"Environment variable '{e.env_var}' not set."
                f" Export it with: export {e.env_var}=..."
            )
        case CredentialErrorKind.COMMAND_MISSING:
            return (
                "credential-command is required when credential-provider is 'command'"
            )
        case CredentialErrorKind.COMMAND_NOT_RUNNABLE:
            return f"Credential command could not be started ({command[0]}): {e.detail}"
        case CredentialErrorKind.COMMAND_FAILED:
            return (
                f"Credential command failed (exit {e.exit_code}):"
                f" {shlex.join(command)}\nstderr: {e.detail}"
            )
        case CredentialErrorKind.EMPTY:
            return (
                f"Credential provider '{e.provider}' returned an empty"
                f" secret for id '{e.credential_id}'."
            )


def keyring_status_json(
    cfg: Config,
    results: list[CredentialPrefetch],
) -> dict[str, Any]:
    """
    Build ``credentials keyring-status -o json``.

    Every configured credential id with what uses it, and, when the provider can be
    checked ahead of a run, whether it was available (and why not).
    """
    checked = is_prefetchable(cfg.credential_provider)
    by_id = {r.credential_id: r for r in results}
    return {
        "provider": cfg.credential_provider,
        "checked": checked,
        "credentials": {
            credential_id: {
                "volumes": list(uses.volumes),
                "syncs": list(uses.syncs),
                **(
                    _result_json(by_id[credential_id]) if credential_id in by_id else {}
                ),
            }
            for credential_id, uses in sorted(collect_credential_uses(cfg).items())
        },
    }


def _result_json(result: CredentialPrefetch) -> dict[str, Any]:
    error = result.error
    return {
        "available": result.success,
        **({"source": result.source} if result.source is not None else {}),
        **(
            {"error": credential_error_message(error), "reason": error.kind}
            if error is not None
            else {}
        ),
    }


def build_keyring_status_table(
    cfg: Config,
    results: list[CredentialPrefetch],
) -> Table:
    """Return the table of each credential: what uses it, its provider and status."""
    table = Table(title="Credential Status:")
    table.add_column("Credential")
    table.add_column("Used by")
    table.add_column("Provider")
    table.add_column("Status")
    for result in results:
        # Credential ids, slugs and error details are free-form: Text keeps
        # a bracket in them from being read as a style tag.
        table.add_row(
            Text(result.credential_id),
            Text(
                ", ".join(
                    [
                        *(f"volume {slug}" for slug in result.uses.volumes),
                        *(f"sync {slug}" for slug in result.uses.syncs),
                    ],
                ),
            ),
            cfg.credential_provider.value,
            _status_text(result),
        )
    return table


def _status_text(result: CredentialPrefetch) -> Text:
    severity, label = _status(result)
    return Text(f"{severity_symbol(severity)} {label}", style=severity_style(severity))


def _status(result: CredentialPrefetch) -> tuple[Severity, str]:
    match result:
        case CredentialPrefetch(success=True, source=str(source)):
            return Severity.OK, f"available (from {source})"
        case CredentialPrefetch(success=True):
            return Severity.OK, "available"
        case CredentialPrefetch(error=CredentialError() as error):
            return Severity.ERROR, f"missing ({credential_error_message(error)})"
        case _:
            return Severity.ERROR, "missing"
