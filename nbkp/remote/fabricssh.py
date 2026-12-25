"""
Running remote commands over SSH with Fabric and Paramiko.

Connections honour each endpoint's connection options and host-key policy,
tunnel through its proxy chain, and are reused inside a
:func:`~nbkp.remote.pool.connection_scope`.
"""

import subprocess
import time
from collections.abc import Callable, Hashable
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, suppress
from dataclasses import dataclass
from functools import partial, reduce
from pathlib import Path
from typing import cast, override

import paramiko
from fabric import Connection
from tenacity import (
    Retrying,
    retry_if_exception,
    stop_after_attempt,
    wait_chain,
    wait_fixed,
)

from nbkp.config import SshConnectionOptions, SshEndpoint
from nbkp.remote.agentkeys import agent_keys, find_key
from nbkp.remote.connection_lost import ConnectionLostError
from nbkp.remote.errors import is_auth_error, ssh_connection_errors
from nbkp.remote.hostkeys import UnknownHostKeyError
from nbkp.remote.keepalive import close_when_silent
from nbkp.remote.pool import ConnectionPool, active_pool
from nbkp.remote.ssh import only_offers_its_key, shell_join

_NO_EXIT_STATUS = -1
"""What Paramiko's ``recv_exit_status`` returns when the server sent none."""


def _build_single_connection(
    server: SshEndpoint,
    keys: tuple[paramiko.PKey, ...],
    gateway: Connection | None = None,
) -> Connection:
    opts = server.connection_options
    only_its_key = only_offers_its_key(server)
    connect_kwargs: dict[str, object] = {
        "allow_agent": opts.allow_agent and not only_its_key,
        "look_for_keys": opts.look_for_keys and not only_its_key,
        "compress": opts.compress,
        **{
            k: v
            for k, v in {
                "banner_timeout": opts.banner_timeout,
                "auth_timeout": opts.auth_timeout,
                "channel_timeout": opts.channel_timeout,
                "disabled_algorithms": opts.disabled_algorithms,
                "key_filename": server.key,
                # Paramiko tries this one before any other.
                "pkey": (
                    find_key(server.key, keys)
                    if server.key is not None and opts.allow_agent
                    else None
                ),
            }.items()
            if v is not None
        },
    }

    conn = Connection(
        host=server.host,
        port=server.port,
        user=server.user,
        connect_kwargs=connect_kwargs,
        connect_timeout=opts.connect_timeout,
        forward_agent=opts.forward_agent,
        gateway=gateway,
    )

    # fabric declares ``client = None`` on the class, so it reads as optional,
    # but ``Connection.__init__`` always sets an SSHClient. Retire the cast
    # when fabric ships type hints.
    configure_host_key_verification(cast("paramiko.SSHClient", conn.client), opts)
    return conn


class _RejectUnknownHostKey(paramiko.MissingHostKeyPolicy):
    """
    Reject an unknown host key with a dedicated exception.

    Like ``paramiko.RejectPolicy``, but the dedicated exception classifies an unknown
    host as an authentication failure rather than as an unreachable host
    (``RejectPolicy`` raises a bare ``SSHException``).
    """

    @override
    def missing_host_key(  # noqa: DC04 -- Paramiko calls it
        self,
        client: paramiko.SSHClient,
        hostname: str,
        key: paramiko.PKey,
    ) -> None:
        raise UnknownHostKeyError(hostname)


#: OpenSSH's default ``GlobalKnownHostsFile``: host keys trusted for every user.
GLOBAL_KNOWN_HOSTS_FILES = (
    Path("/etc/ssh/ssh_known_hosts"),
    Path("/etc/ssh/ssh_known_hosts2"),
)


def configure_host_key_verification(
    client: paramiko.SSHClient,
    opts: SshConnectionOptions,
    *,
    global_known_hosts_files: tuple[Path, ...] = GLOBAL_KNOWN_HOSTS_FILES,
) -> None:
    """
    Mirror OpenSSH's host key verification, which the rsync path uses.

    With strict checking, the host key must already be in ``known-hosts-file`` (which
    replaces ``~/.ssh/known_hosts``, like ``UserKnownHostsFile``). Without one, the
    system-wide *global_known_hosts_files* are trusted too, as OpenSSH trusts its
    ``GlobalKnownHostsFile``. Fabric's own default is to trust any host key without
    loading a known_hosts file at all.
    """
    # A missing file is an empty one for OpenSSH: every host is unknown.
    known_hosts = (
        Path(opts.known_hosts_file).expanduser()
        if opts.known_hosts_file is not None
        else None
    )
    if not opts.strict_host_key_checking:
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        if known_hosts is not None and known_hosts.exists():
            client.load_host_keys(str(known_hosts))
        return

    client.set_missing_host_key_policy(_RejectUnknownHostKey())
    if known_hosts is None:
        # Loaded first, so the user's own file wins a conflicting entry.
        for global_file in global_known_hosts_files:
            # OpenSSH skips a global file it cannot read, like a missing one.
            with suppress(OSError):
                client.load_system_host_keys(str(global_file))
        client.load_system_host_keys()
    elif known_hosts.exists():
        client.load_system_host_keys(str(known_hosts))


def _build_hops(
    endpoints: list[SshEndpoint],
    keys: tuple[paramiko.PKey, ...],
) -> tuple[Connection, ...]:
    """
    Build the connections to *endpoints*, from the first proxy to the target.

    Each is the next one's gateway.
    """
    return reduce(partial(_add_hop, keys), endpoints, ())


def _add_hop(
    keys: tuple[paramiko.PKey, ...],
    hops: tuple[Connection, ...],
    endpoint: SshEndpoint,
) -> tuple[Connection, ...]:
    gateway = hops[-1] if hops else None
    return (*hops, _build_single_connection(endpoint, keys, gateway))


@dataclass(frozen=True)
class _OpenConnection:
    """An open connection to a host, and all that it holds open."""

    target: Connection
    resources: ExitStack

    def close(self) -> None:
        # Closes each one, even when closing another raises.
        self.resources.close()


def _close_hop(hop: Connection) -> None:
    # A hop that is already gone has nothing left to release.
    with suppress(*ssh_connection_errors()):
        hop.close()


def _open_connection(
    server: SshEndpoint,
    proxy_chain: list[SshEndpoint] | None = None,
) -> _OpenConnection:
    endpoints = [*(proxy_chain or []), server]
    # Everything opened is registered here at once. An error closes it all, a failed
    # authentication included, which leaves the transport connected.
    with ExitStack() as resources:
        # Kept as long as the connection, since Fabric may sign in again with the key.
        keys = (
            resources.enter_context(agent_keys())
            if any(e.key and e.connection_options.allow_agent for e in endpoints)
            else ()
        )
        hops = _build_hops(endpoints, keys)
        # Fabric's close() leaves a connection's gateway open, so every hop is
        # closed. The last one registered, the target, is the first closed.
        for hop in hops:
            resources.callback(_close_hop, hop)
        conn = hops[-1]
        # Fabric connects lazily: the transport only exists once open.
        conn.open()
        if server.connection_options.server_alive_interval is not None:
            resources.enter_context(
                close_when_silent(
                    # fabric declares ``transport = None`` on the class; open() above
                    # has just set it.
                    cast("paramiko.Transport", conn.transport),
                    server.connection_options.server_alive_interval,
                ),
            )
        return _OpenConnection(conn, resources.pop_all())


def _run_on_connection(
    conn: Connection,
    cmd_string: str,
    stdin: str | None,
) -> subprocess.CompletedProcess[str]:
    """
    Run *cmd_string* on a session channel of our own.

    *stdin* goes to its stdin, which is then closed.

    Not ``conn.run``: Fabric writes stdin from a worker thread, and when the
    command exits before reading it (``udisksctl unlock`` on a device udisks
    does not know yet), that thread fails on the closed channel and
    ``conn.run`` raises instead of returning, losing the command's stderr and
    exit status (https://github.com/fabric/fabric/issues/2351). Go back to
    ``conn.run`` once Fabric fixes that or offers a supported way to run a
    command that may exit without reading its input.
    """
    channel = conn.create_session()
    try:
        channel.exec_command(cmd_string)
        _send_input(channel, (stdin or "").encode())
        stdout, stderr = _read_output(channel)
        return subprocess.CompletedProcess(
            args=cmd_string,
            returncode=_exit_status(channel),
            stdout=stdout,
            stderr=stderr,
        )
    finally:
        channel.close()


def _exit_status(channel: paramiko.Channel) -> int:
    """
    Return the command's exit status, raising when the connection dropped mid-command.

    Paramiko returns -1 when no exit status arrived. Returned as is, a dropped
    connection would read as the command's answer: a tool not installed, a device
    not plugged in. A command killed by a signal also sends no exit status, but on
    a transport that is still up, so only a closed transport is a lost connection.
    """
    status = int(channel.recv_exit_status())
    if status == _NO_EXIT_STATUS and not channel.get_transport().is_active():
        raise ConnectionLostError
    return status


def _send_input(channel: paramiko.Channel, data: bytes) -> None:
    # A command may exit without reading its input; its output and exit
    # status are what tell the caller why, so a closed channel is no error.
    with suppress(OSError):
        channel.sendall(data)
        channel.shutdown_write()


def _read_output(channel: paramiko.Channel) -> tuple[str, str]:
    # stderr is read on its own thread: stdout and stderr share the channel's
    # window, so reading one to the end first would stall a command that
    # fills the window with the other.
    with ThreadPoolExecutor(max_workers=1) as executor:
        stderr = executor.submit(channel.makefile_stderr("rb").read)
        stdout = channel.makefile("rb").read()
        return _decode(stdout), _decode(stderr.result())


def _decode(output: bytes) -> str:
    return output.decode(errors="replace")


def run_remote_command(
    server: SshEndpoint,
    command: list[str],
    proxy_chain: list[SshEndpoint] | None = None,
    stdin: str | None = None,
    *,
    idempotent: bool = False,
    sleep: Callable[[float], None] = time.sleep,
) -> subprocess.CompletedProcess[str]:
    """
    Run *command* on *server*.

    Reuses an open connection inside a :func:`~nbkp.remote.pool.connection_scope`, and
    connects just for this command otherwise.

    An *idempotent* command (a read-only probe) whose connection drops is run again
    on a fresh connection, after 1 s and then 3 s, when the host has answered during
    this scope: a host that never answered is most likely absent, and absence must
    stay quick to detect. A refused authentication is never retried, and neither is a
    command that is not *idempotent*: it may have done its work before the drop. A
    command that returns, whatever its exit status, is never retried: that is its
    answer.

    Once a host did not answer, later commands to it in the same scope, idempotent or
    not, fail at once with the same error rather than wait for it again.
    """
    attempt = partial(_run_once, server, proxy_chain, shell_join(command), stdin)
    if not idempotent:
        return attempt()
    return Retrying(
        stop=stop_after_attempt(3),
        # Long enough for a Wi-Fi roam or a NAT rebinding to settle, short enough
        # that a host gone for good costs a few seconds, not a run.
        wait=wait_chain(wait_fixed(1), wait_fixed(3)),
        retry=retry_if_exception(
            partial(_worth_retrying, server=server, proxy_chain=proxy_chain),
        ),
        reraise=True,
        sleep=sleep,
    )(attempt)


def _worth_retrying(
    error: BaseException,
    *,
    server: SshEndpoint,
    proxy_chain: list[SshEndpoint] | None,
) -> bool:
    """Tell whether *error* is a dropped connection to a host that has answered."""
    if not isinstance(error, ssh_connection_errors()):
        # A programming error, not a transport failure: let it through.
        return False
    if is_auth_error(error):
        # The host answered and refused us: asking again gets the same answer.
        return False
    if isinstance(error, ConnectionLostError):
        # The connection opened, then dropped mid-command.
        return True
    pool = active_pool()
    return pool is not None and pool.has_answered(_pool_key(server, proxy_chain))


def _run_once(
    server: SshEndpoint,
    proxy_chain: list[SshEndpoint] | None,
    cmd_string: str,
    stdin: str | None,
) -> subprocess.CompletedProcess[str]:
    pool = active_pool()
    if pool is None:
        opened = _open_connection(server, proxy_chain)
        try:
            return _run_on_connection(opened.target, cmd_string, stdin)
        finally:
            opened.close()
    else:
        return _run_pooled(pool, server, proxy_chain, cmd_string, stdin)


def _run_pooled(
    pool: ConnectionPool,
    server: SshEndpoint,
    proxy_chain: list[SshEndpoint] | None,
    cmd_string: str,
    stdin: str | None,
) -> subprocess.CompletedProcess[str]:
    key = _pool_key(server, proxy_chain)
    open_ = partial(_open_connection, server, proxy_chain)
    opened, reused = _get_or_open(pool, key, open_)
    if reused and not opened.target.is_connected:
        # The transport noticed the connection drop (server restart, network
        # change) since the previous command.
        pool.discard(key)
        opened, reused = _get_or_open(pool, key, open_)
    try:
        return _run_on_connection(opened.target, cmd_string, stdin)
    except ConnectionLostError:
        # The command started and may have done its work (an unlock, a delete):
        # only run_remote_command may run it again, and only when its caller
        # declared it idempotent.
        pool.discard(key)
        raise
    except OSError, EOFError, paramiko.SSHException:
        pool.discard(key)
        if not reused:
            raise
    # A reused connection can be dead without the transport knowing yet (a
    # NAT or firewall dropped it). Apart from ConnectionLostError, handled
    # above, _run_on_connection raises a transport error only while opening the
    # session channel or starting the command, and a failed write of its input
    # is ignored. The command therefore never started, and running it once more
    # on a fresh connection is safe.
    fresh, _ = _get_or_open(pool, key, open_)
    return _run_on_connection(fresh.target, cmd_string, stdin)


def _pool_key(server: SshEndpoint, proxy_chain: list[SshEndpoint] | None) -> Hashable:
    # Endpoints hold dicts (disabled-algorithms), so they are not hashable:
    # key on their full serialized settings instead.
    return tuple(ep.model_dump_json() for ep in [server, *(proxy_chain or [])])


def _means_absent(error: Exception) -> bool:
    """Tell whether *error*, raised on connecting, is that of a host out of reach."""
    return isinstance(error, ssh_connection_errors()) and not is_auth_error(error)


def _get_or_open(
    pool: ConnectionPool,
    key: Hashable,
    open_: Callable[[], _OpenConnection],
) -> tuple[_OpenConnection, bool]:
    opened, reused = pool.get_or_open(key, open_, means_absent=_means_absent)
    # Only this module fills the pool, always with _OpenConnection values.
    return (cast("_OpenConnection", opened), reused)
