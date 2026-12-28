"""
Setting up the hosts that nbkp backs up to.

This package's public interface: what a host needs before nbkp can mount volumes there,
which :mod:`nbkp.mountengine` works out.
"""

from nbkp.mountengine.udisks.host_setup import (
    ALL_PARTS,
    CONSOLE_HELPERS,
    DRIVE_TOOLS,
    BackupTools,
    Distro,
    SetupPart,
    SetupStep,
    Snippet,
    generate_setup_script,
    setup_steps,
)
from nbkp.mountengine.udisks.hosts import LinuxHost, linux_hosts, volumes_on

__all__ = [
    "ALL_PARTS",
    "CONSOLE_HELPERS",
    "DRIVE_TOOLS",
    "BackupTools",
    "Distro",
    "LinuxHost",
    "SetupPart",
    "SetupStep",
    "Snippet",
    "generate_setup_script",
    "linux_hosts",
    "setup_steps",
    "volumes_on",
]
