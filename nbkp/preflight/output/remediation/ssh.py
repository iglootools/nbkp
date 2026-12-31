"""
Fixes for SSH endpoint errors and warnings.

Unreachable hosts, refused keys, unknown host keys, excluded locations.
"""

import shlex

from rich.text import Text

from nbkp.config import (
    DEFAULT_SSH_PORT,
    SshEndpoint,
)
from nbkp.disks import OLDEST_SUPPORTED_MACOS, OLDEST_SUPPORTED_VERACRYPT, TCRYPT_CONF
from nbkp.preflight.output.remediation.common import (
    BTRFS_INSTALL,
    COREUTILS_INSTALL,
    FIX,
    FSCRYPT_DETAILS,
    GOCRYPTFS_DETAILS,
    LSBLK_DETAILS,
    PYTHON_DETAILS,
    RSYNC_INSTALL,
    STDIO_BRIDGE_DETAILS,
    STEP,
    STEP_CMD,
    TCRYPT_DETAILS,
    UDEVADM_DETAILS,
    UDISKS_BTRFS_DETAILS,
    UDISKS_LVM_DETAILS,
    UDISKSCTL_DETAILS,
    UDISKSD_DETAILS,
    UTIL_LINUX_INSTALL,
    VERACRYPT_INSTALL,
    ZFS_INSTALL,
    Lines,
    TroubleshootContext,
    endpoint_proxy_chain,
    format_command,
    format_line,
    install_lines,
    titled_lines,
)
from nbkp.preflight.status.ssh import (
    SshEndpointErrorKind,
    SshEndpointStatus,
    SshEndpointWarningKind,
)
from nbkp.remote.ssh import (
    format_known_hosts_option,
    format_proxy_jump_chain,
    ssh_prefix,
)


def _ssh_copy_id_cmd(server: SshEndpoint, proxy_chain: list[SshEndpoint] | None) -> str:
    user_host = server.destination
    return shlex.join(
        [
            "ssh-copy-id",
            *(
                ["-o", f"ProxyJump={format_proxy_jump_chain(proxy_chain)}"]
                if proxy_chain is not None and len(proxy_chain) > 0
                else []
            ),
            *(["-p", str(server.port)] if server.port != DEFAULT_SSH_PORT else []),
            *(["-i", server.key] if server.key is not None else []),
            user_host,
        ],
    )


def _ssh_auth_steps(
    server: SshEndpoint,
    proxy_chain: list[SshEndpoint] | None,
) -> Lines:
    echo_ok = shlex.join([*ssh_prefix(server, proxy_chain), "echo", "ok"])
    return [
        format_line(
            STEP,
            "1. Ensure the key exists:"
            if server.key is not None
            else "1. Generate a key:",
        ),
        format_command(
            shlex.join(["ls", "-l", server.key])
            if server.key is not None
            else "ssh-keygen -t ed25519",
            STEP_CMD,
        ),
        format_line(STEP, "2. Copy it to the server:"),
        format_command(_ssh_copy_id_cmd(server, proxy_chain), STEP_CMD),
        format_line(STEP, "3. Verify passwordless login:"),
        format_command(echo_ok, STEP_CMD),
    ]


def _ssh_unreachable(status: SshEndpointStatus, ctx: TroubleshootContext) -> Lines:
    server = ctx.config.ssh_endpoints.get(status.slug)
    cause = status.diagnostics.ssh_error
    if server is None:
        return [format_line(FIX, "SSH endpoint is unreachable.")]
    else:
        proxy_chain = endpoint_proxy_chain(ctx.config, server)
        return [
            format_line(FIX, "Server ", server.host, " is unreachable."),
            *(
                [format_line(FIX, "Cause: ", (cause, "italic"))]
                if cause is not None
                else []
            ),
            format_line(FIX, "Verify connectivity:"),
            format_command(
                shlex.join([*ssh_prefix(server, proxy_chain), "echo", "ok"]),
                STEP,
            ),
            format_line(FIX, "If authentication fails:"),
            *_ssh_auth_steps(server, proxy_chain),
        ]


def _ssh_auth_failed(status: SshEndpointStatus, ctx: TroubleshootContext) -> Lines:
    """
    Explain the fix when the host answered but refused the connection.

    It refused the key, or its host key is unknown or changed.
    """
    server = ctx.config.ssh_endpoints.get(status.slug)
    host = server.host if server is not None else status.slug
    known_hosts_file = (
        server.connection_options.known_hosts_file if server is not None else None
    )
    # known_hosts records a non-default port as "[host]:port".
    known_hosts_name = (
        host
        if server is None or server.port == DEFAULT_SSH_PORT
        else f"[{host}]:{server.port}"
    )
    cause = status.diagnostics.ssh_error
    return [
        format_line(FIX, "Server ", host, " refused the connection."),
        *(
            [format_line(FIX, "Cause: ", (cause, "italic"))]
            if cause is not None
            else []
        ),
        *(
            _unknown_host_key_steps(server, endpoint_proxy_chain(ctx.config, server))
            if server is not None
            else []
        ),
        format_line(
            FIX,
            "If the host key changed (reinstalled host), verify it out of band, then:",
        ),
        format_command(
            shlex.join(
                [
                    "ssh-keygen",
                    *(["-f", known_hosts_file] if known_hosts_file is not None else []),
                    "-R",
                    known_hosts_name,
                ],
            ),
            STEP,
        ),
        *(
            [
                format_line(FIX, "If the key is not authorized:"),
                *_ssh_auth_steps(server, endpoint_proxy_chain(ctx.config, server)),
            ]
            if server is not None
            else []
        ),
    ]


def _unknown_host_key_steps(
    server: SshEndpoint,
    proxy_chain: list[SshEndpoint] | None,
) -> Lines:
    """
    List the steps that add an unknown host key.

    Nbkp never trusts a host key on first use while ``strict-host-key-checking`` is on:
    the operator adds it once, after comparing the fingerprint OpenSSH shows with the
    host's own.
    """
    known_hosts_file = server.connection_options.known_hosts_file
    ssh = ssh_prefix(server, proxy_chain)
    return [
        format_line(
            FIX,
            "If the host key is not known yet, connect once with ssh, check the "
            "fingerprint it shows against the host's, and accept it:",
        ),
        format_command(
            shlex.join(
                [
                    ssh[0],
                    *(
                        ["-o", format_known_hosts_option(known_hosts_file)]
                        if known_hosts_file is not None
                        else []
                    ),
                    *ssh[1:],
                    "true",
                ],
            ),
            STEP,
        ),
    ]


def format_ssh_endpoint_error_fix(
    status: SshEndpointStatus,
    error: SshEndpointErrorKind,
    ctx: TroubleshootContext,
) -> Lines:
    """Return the fix for the SSH endpoint error *error* on the endpoint *status*."""
    slug = status.slug
    match error:
        case SshEndpointErrorKind.UNREACHABLE:
            return _ssh_unreachable(status, ctx)
        case SshEndpointErrorKind.AUTH_FAILED:
            return _ssh_auth_failed(status, ctx)
        case SshEndpointErrorKind.LOCATION_EXCLUDED:
            return _location_excluded(ctx)
        case SshEndpointErrorKind.NOT_LINUX:
            return _not_linux(status)
        case SshEndpointErrorKind.RSYNC_NOT_FOUND:
            return install_lines("rsync", slug, RSYNC_INSTALL)
        case SshEndpointErrorKind.RSYNC_TOO_OLD:
            return [
                format_line(
                    FIX,
                    "rsync 3.1+ is required on ",
                    slug,
                    ". Install or upgrade:",
                ),
                format_command(RSYNC_INSTALL, STEP),
            ]
        case SshEndpointErrorKind.BTRFS_NOT_FOUND:
            return install_lines("btrfs-progs", slug, BTRFS_INSTALL)
        case SshEndpointErrorKind.ZFS_NOT_FOUND:
            return [
                *install_lines("zfs", slug, ZFS_INSTALL),
                format_line(
                    FIX,
                    "When it is installed, it is in a directory that is not in your"
                    " PATH, as on Debian, where only root has /usr/sbin in it. Link it"
                    " from one that is:",
                ),
                format_command("sudo ln -s /usr/sbin/zfs /usr/local/bin/zfs", STEP),
            ]
        case SshEndpointErrorKind.STAT_NOT_FOUND:
            return install_lines("coreutils (stat)", slug, COREUTILS_INSTALL)
        case SshEndpointErrorKind.FINDMNT_NOT_FOUND:
            return install_lines("util-linux (findmnt)", slug, UTIL_LINUX_INSTALL)
        case SshEndpointErrorKind.UDISKSCTL_NOT_FOUND:
            return titled_lines(
                Text.assemble("udisksctl not found on ", slug, "."),
                UDISKSCTL_DETAILS,
            )
        case SshEndpointErrorKind.UDISKSD_NOT_RUNNING:
            return titled_lines(
                Text.assemble(
                    "udisksd (the udisks2 daemon) is not running on ",
                    slug,
                    ".",
                ),
                UDISKSD_DETAILS,
            )
        case SshEndpointErrorKind.LSBLK_NOT_FOUND:
            return titled_lines(
                Text.assemble("lsblk not found on ", slug, "."),
                LSBLK_DETAILS,
            )
        case SshEndpointErrorKind.UDEVADM_NOT_FOUND:
            return titled_lines(
                Text.assemble("udevadm not found on ", slug, "."),
                UDEVADM_DETAILS,
            )
        case SshEndpointErrorKind.STDIO_BRIDGE_NOT_FOUND:
            return titled_lines(
                Text.assemble("systemd-stdio-bridge not found on ", slug, "."),
                STDIO_BRIDGE_DETAILS,
            )
        case SshEndpointErrorKind.TCRYPT_NOT_ENABLED:
            return titled_lines(
                Text.assemble(TCRYPT_CONF, " does not exist on ", slug, "."),
                TCRYPT_DETAILS,
            )
        case SshEndpointErrorKind.UDISKS_LVM_MODULE_MISSING:
            return titled_lines(
                Text.assemble("The udisks2 LVM module is not installed on ", slug, "."),
                UDISKS_LVM_DETAILS,
            )
        case SshEndpointErrorKind.PYTHON_NOT_FOUND:
            return titled_lines(
                Text.assemble("python3 not found on ", slug, "."),
                PYTHON_DETAILS,
            )
        case SshEndpointErrorKind.FSCRYPT_NOT_FOUND:
            return titled_lines(
                Text.assemble("fscrypt not found on ", slug, "."),
                FSCRYPT_DETAILS,
            )
        case SshEndpointErrorKind.FSCRYPT_NOT_SET_UP:
            return [
                format_line(
                    FIX,
                    "fscrypt has no settings on ",
                    slug,
                    ", as after its installation. This writes them:",
                ),
                format_command("sudo fscrypt setup", STEP),
            ]
        case SshEndpointErrorKind.GOCRYPTFS_NOT_FOUND:
            return titled_lines(
                Text.assemble("gocryptfs not found on ", slug, "."),
                GOCRYPTFS_DETAILS,
            )
        case SshEndpointErrorKind.FUSERMOUNT_NOT_FOUND:
            return titled_lines(
                Text.assemble("fusermount3 not found on ", slug, "."),
                GOCRYPTFS_DETAILS,
            )
        case SshEndpointErrorKind.DISKUTIL_NOT_FOUND:
            return [
                format_line(
                    FIX,
                    "The apfs, disk-image and veracrypt mount engines work on macOS"
                    " only. On Linux, the udisks engine mounts drives and images. It"
                    " opens VeraCrypt volumes too, with encryption.type: veracrypt.",
                ),
            ]
        case SshEndpointErrorKind.MACOS_TOO_OLD:
            return _macos_too_old(status)
        case SshEndpointErrorKind.VERACRYPT_NOT_FOUND:
            return [
                format_line(FIX, "Install VeraCrypt in /Applications, with FUSE-T:"),
                format_command(VERACRYPT_INSTALL, STEP),
            ]
        case SshEndpointErrorKind.VERACRYPT_WITHOUT_FUSE_T:
            return [
                format_line(
                    FIX,
                    "nbkp needs the build of VeraCrypt that uses FUSE-T, and FUSE-T"
                    " itself. The other build uses macFUSE. Remove it if you have it:",
                ),
                format_command("brew uninstall --cask veracrypt", STEP),
                format_line(FIX, "Then install the one that uses FUSE-T:"),
                format_command(VERACRYPT_INSTALL, STEP),
            ]
        case SshEndpointErrorKind.VERACRYPT_TOO_OLD:
            return _veracrypt_too_old(status)


def _not_linux(status: SshEndpointStatus) -> Lines:
    found = status.diagnostics.remote_os
    return [
        format_line(
            FIX,
            "nbkp supports only Linux on a remote host. ",
            *(
                [status.slug, " has no 'uname', which every Linux has."]
                if found is None or found == ""
                else ["'uname -s' says that ", status.slug, " runs ", found, "."]
            ),
        ),
        format_line(
            FIX,
            "For the files of a Mac, run nbkp on that Mac. For those of Windows, run"
            " it there in WSL2.",
        ),
    ]


def _macos_too_old(status: SshEndpointStatus) -> Lines:
    tools = status.diagnostics.mount_tools
    found = tools.macos_version if tools is not None else None
    return [
        format_line(
            FIX,
            "The apfs, disk-image and veracrypt mount engines need macOS ",
            str(OLDEST_SUPPORTED_MACOS),
            " or later",
            *([", and this is ", found] if found is not None else []),
            ". Upgrade macOS, or remove the volume's mount section and mount it"
            " yourself.",
        ),
    ]


def _veracrypt_too_old(status: SshEndpointStatus) -> Lines:
    tools = status.diagnostics.mount_tools
    found = tools.veracrypt_version if tools is not None else None
    return [
        format_line(
            FIX,
            "The veracrypt mount engine needs VeraCrypt ",
            OLDEST_SUPPORTED_VERACRYPT,
            " or later",
            *([", and this is ", found] if found is not None else []),
            ". Upgrade it:",
        ),
        format_command("brew upgrade --cask veracrypt-fuse-t", STEP),
    ]


def _location_excluded(ctx: TroubleshootContext) -> Lines:
    excluded = ", ".join(ctx.invocation.exclude_locations)
    return [
        format_line(
            FIX,
            "All SSH endpoints for volumes on this host are at an excluded location",
            *([" (", excluded, ")"] if excluded else []),
            ". Remove --exclude-location or add an endpoint at a different location.",
        ),
    ]


def format_ssh_endpoint_warning_fix(
    status: SshEndpointStatus,
    warning: SshEndpointWarningKind,
) -> Lines:
    """Return the fix for the SSH endpoint warning *warning* on *status*."""
    match warning:
        case SshEndpointWarningKind.UDISKS_BTRFS_MODULE_MISSING:
            return titled_lines(
                Text.assemble(
                    "udisks2 btrfs module not installed on ",
                    status.slug,
                    ".",
                ),
                UDISKS_BTRFS_DETAILS,
            )
