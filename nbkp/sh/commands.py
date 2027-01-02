"""Shell command snippets that run on a volume's host (local or over SSH)."""

from nbkp.config import LocalVolume, RemoteVolume
from nbkp.remote.dispatch import build_tool_lookup_args
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.remote.ssh import build_ssh_base_args
from nbkp.sh.quoting import quote, quote_args, remote_command

# Preflight function return codes, interpreted by ``nbkp_run_sync`` and
# ``nbkp_enforce_strictness`` in the template.
BROKEN = 1
INACTIVE = 2
DRY_RUN_PENDING = 3
BLOCKED = 4


def vol_cmd(
    vol: LocalVolume | RemoteVolume,
    args: list[str],
    resolved_endpoints: ResolvedEndpoints,
) -> str:
    """Shell command running *args* on the host that holds *vol*."""
    match vol:
        case LocalVolume():
            return quote_args(args)
        case RemoteVolume():
            ep = resolved_endpoints[vol.slug]
            ssh_args = build_ssh_base_args(ep.server, ep.proxy_chain)
            return f"{quote_args(ssh_args)} {quote(remote_command(args))}"


def which_cmd(
    vol: LocalVolume | RemoteVolume,
    command: str,
    resolved_endpoints: ResolvedEndpoints,
) -> str:
    """Shell condition: *command* is available on the volume's host."""
    match vol:
        case LocalVolume():
            return f"command -v {quote(command)} >/dev/null 2>&1"
        case RemoteVolume():
            lookup = vol_cmd(vol, build_tool_lookup_args(command), resolved_endpoints)
            return f"{lookup} >/dev/null 2>&1"


def output_of(
    vol: LocalVolume | RemoteVolume,
    args: list[str],
    resolved_endpoints: ResolvedEndpoints,
) -> str:
    """Double-quoted command substitution capturing stdout (never fails)."""
    return f'"$({vol_cmd(vol, args, resolved_endpoints)} 2>/dev/null || true)"'


def guard(condition: str, message: str, code: int) -> str:
    """
    ``condition || { log message; return code; }``.

    *message* is passed to ``nbkp_log`` as a single quoted word, so paths
    inside it are never interpreted by the shell.
    """
    level = "INACTIVE" if code in {INACTIVE, DRY_RUN_PENDING} else "ERROR"
    return (
        f"{condition} || {{ nbkp_log {quote(f'{level}: {message}')}; return {code}; }}"
    )


def guard_but_in_dry_run(condition: str, message: str) -> str:
    """Return a :func:`guard` that blocks the sync, and only warns in a dry run."""
    return (
        f"{condition} || {{ nbkp_log {quote(f'ERROR: {message}')};"
        f' [ "$NBKP_DRY_RUN" = true ] || return {BLOCKED}; }}'
    )


def snapshot_date_format(vol: LocalVolume | RemoteVolume, platform: str) -> str:
    """
    ``date`` format for snapshot names.

    Colons (ISO 8601) on Linux/remote; hyphens on macOS local volumes,
    where APFS/HFS+ forbids colons in filenames.
    """
    match vol:
        case LocalVolume() if platform == "darwin":
            return "+%Y-%m-%dT%H-%M-%S.000Z"
        case _:
            return "+%Y-%m-%dT%H:%M:%S.000Z"
