"""
Building ``ssh`` command lines for endpoints and their proxy chains.

Covers the arguments nbkp runs ``ssh`` and rsync's ``-e`` with, and the
commands it prints for the operator to copy-paste.
"""

import os
import re
import shlex
from functools import reduce

from nbkp.config import (
    DEFAULT_SSH_PORT,
    LocalVolume,
    RemoteVolume,
    SshConnectionOptions,
    SshEndpoint,
)
lazy from nbkp.remote.endpoints import ResolvedEndpoints


def format_known_hosts_option(known_hosts_file: str) -> str:
    r"""
    Format the ``UserKnownHostsFile=<path>`` option.

    The value is double-quoted when it holds whitespace or a quote: OpenSSH splits the
    value on whitespace into several files unless it is quoted, and unescapes ``\\`` and
    ``\"`` inside quotes.
    """
    if re.search(r'[\s"\\]', known_hosts_file) is None:
        return f"UserKnownHostsFile={known_hosts_file}"
    else:
        escaped = re.sub(r'(["\\])', r"\\\1", known_hosts_file)
        return f'UserKnownHostsFile="{escaped}"'


def _ssh_o_options(opts: SshConnectionOptions) -> list[str]:
    return [
        opt
        for opt in [
            f"ConnectTimeout={opts.connect_timeout}",
            "BatchMode=yes",
            "Compression=yes" if opts.compress else None,
            (
                f"ServerAliveInterval={opts.server_alive_interval}"
                if opts.server_alive_interval is not None
                else None
            ),
            "StrictHostKeyChecking=no" if not opts.strict_host_key_checking else None,
            (
                format_known_hosts_option(opts.known_hosts_file)
                if opts.known_hosts_file is not None
                else None
            ),
            # Suppress the "Permanently added ... to the list of known hosts"
            # warning ssh would print on every connection when host-key
            # verification is fully disabled. With a real file it is printed
            # once per new host, and other warnings stay worth seeing.
            (
                "LogLevel=ERROR"
                if not opts.strict_host_key_checking
                and opts.known_hosts_file == os.devnull
                else None
            ),
            "ForwardAgent=yes" if opts.forward_agent else None,
        ]
        if opt is not None
    ]


def only_offers_its_key(endpoint: SshEndpoint) -> bool:
    """
    Tell whether nbkp's own config names the key of *endpoint*, the only one to offer.

    A server hangs up after a few keys, six by default, and ``ssh`` offers those of the
    agent before a key that is only in a file. A key that comes from ``~/.ssh/config``
    is left to ``ssh``, whose ``IdentitiesOnly`` the user can set there: it may be a
    default for every host that this one does not accept.
    """
    return endpoint.key is not None and "key" in endpoint.model_fields_set


def _port_and_key_args(endpoint: SshEndpoint) -> list[str]:
    return [
        *(["-p", str(endpoint.port)] if endpoint.port != DEFAULT_SSH_PORT else []),
        *(["-o", "IdentitiesOnly=yes"] if only_offers_its_key(endpoint) else []),
        *(["-i", endpoint.key] if endpoint.key is not None else []),
    ]


def _ssh_endpoint_args(endpoint: SshEndpoint) -> list[str]:
    o_args = [
        arg
        for opt in _ssh_o_options(endpoint.connection_options)
        for arg in ["-o", opt]
    ]
    return [*o_args, *_port_and_key_args(endpoint)]


def _escape_percent(value: str) -> str:
    """Escape ``%`` so ssh's token expansion of a ProxyCommand leaves it literal."""
    return value.replace("%", "%%")


def _build_proxy_hop(proxy: SshEndpoint, inner_cmd: str | None) -> str:
    """
    Build one ProxyCommand hop through *proxy*.

    Ssh runs a ProxyCommand through ``sh -c``, so the hop is shell-quoted
    (``shlex.join``). Ssh also expands ``%`` tokens in the whole value first, so
    everything taken from the endpoint is ``%``-escaped, and a nested command once more
    for each ssh that expands it. Only the hop's own ``%h:%p`` stays unescaped for ssh
    to expand; it contains no shell metacharacters and stays unquoted.
    """
    parts = [
        "ssh",
        *map(_escape_percent, _ssh_endpoint_args(proxy)),
        *(
            ["-o", f"ProxyCommand={_escape_percent(inner_cmd)}"]
            if inner_cmd is not None
            else []
        ),
        "-W",
        "%h:%p",
        _escape_percent(proxy.destination),
    ]
    return shlex.join(parts)


def _build_proxy_command(
    proxies: list[SshEndpoint],
) -> str:
    """
    Build the ProxyCommand that reaches the host through *proxies*.

    Uses ProxyCommand instead of -J so that per-proxy SSH options (e.g.
    StrictHostKeyChecking) are propagated to each hop. *proxies* must not be empty.
    """
    innermost, *outer = proxies
    return reduce(
        lambda cmd, proxy: _build_proxy_hop(proxy, cmd),
        outer,
        _build_proxy_hop(innermost, None),
    )


def _build_ssh_core_args(
    server: SshEndpoint,
    proxy_chain: list[SshEndpoint] | None = None,
) -> list[str]:
    return [
        *_ssh_endpoint_args(server),
        *(
            ["-o", f"ProxyCommand={_build_proxy_command(proxy_chain)}"]
            if proxy_chain is not None and len(proxy_chain) > 0
            else []
        ),
    ]


def build_ssh_base_args(
    server: SshEndpoint,
    proxy_chain: list[SshEndpoint] | None = None,
) -> list[str]:
    """Return args like ``ssh -o ConnectTimeout=10 -o BatchMode=yes [opts] host``."""
    return ["ssh", *_build_ssh_core_args(server, proxy_chain), server.destination]


def build_ssh_e_option(
    server: SshEndpoint,
    proxy_chain: list[SshEndpoint] | None = None,
) -> list[str]:
    """
    Return rsync's ``-e`` option, as a list like this.

        ["-e", "ssh -o ConnectTimeout=10 -o BatchMode=yes ..."]

    rsync splits the ``-e`` value on spaces, honoring single and double
    quotes (but not backslashes), so every argument is POSIX-quoted with
    ``shlex.join`` — which never emits backslashes. This covers a key path
    containing spaces as well as the ProxyCommand value.
    """
    return ["-e", shlex.join(["ssh", *_build_ssh_core_args(server, proxy_chain)])]


def format_remote_path(server: SshEndpoint, path: str) -> str:
    """Return *path* on *server* as an rsync/scp ``destination:path`` argument."""
    return f"{server.destination}:{path}"


# Below: commands printed for the operator to copy-paste (troubleshooting
# output), not run by nbkp itself.


def format_proxy_jump_chain(proxies: list[SshEndpoint]) -> str:
    """Return the value of ``ssh -J`` that jumps through *proxies*, in order."""
    return ",".join(p.host_label for p in proxies)


def ssh_prefix(
    server: SshEndpoint,
    proxy_chain: list[SshEndpoint] | None = None,
) -> list[str]:
    """
    Return the ``ssh`` arguments that reach *server*, for a printed command.

    Unlike :func:`build_ssh_base_args`, it gives only the port, key and ``-J``
    jump chain, so the line stays short enough to read and paste.
    """
    return [
        "ssh",
        *_port_and_key_args(server),
        *(
            ["-J", format_proxy_jump_chain(proxy_chain)]
            if proxy_chain is not None and len(proxy_chain) > 0
            else []
        ),
        server.destination,
    ]


def _quote_arg(arg: str) -> str:
    """
    Shell-quote one argument, keeping a leading ``~`` / ``~/`` expandable.

    Remote volume paths may start with ``~`` (the remote user's home); quoting
    the tilde would stop the remote shell from expanding it.
    """
    match arg.partition("/"):
        case ("~", sep, rest):
            return f"~{sep}{shlex.quote(rest)}" if rest else f"~{sep}"
        case _:
            return shlex.quote(arg)


def shell_join(cmd: list[str]) -> str:
    """Join arguments into a shell command line (``shlex.join``, tilde-aware)."""
    return " ".join(_quote_arg(arg) for arg in cmd)


def wrap_cmd(
    cmd: list[str],
    vol: LocalVolume | RemoteVolume,
    resolved_endpoints: ResolvedEndpoints,
) -> str:
    """
    Render a command as a copy-pasteable shell line, over SSH if remote.

    For a remote volume the quoted command becomes a single argument to
    ``ssh``, which hands it to the remote shell to parse again.
    """
    match vol:
        case LocalVolume():
            return shell_join(cmd)
        case RemoteVolume():
            ep = resolved_endpoints[vol.slug]
            return shlex.join([*ssh_prefix(ep.server, ep.proxy_chain), shell_join(cmd)])
