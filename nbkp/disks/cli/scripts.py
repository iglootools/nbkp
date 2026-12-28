"""What the commands that write a script for drives share."""

from nbkp.cliwiring.scripts import HostScript
from nbkp.config import Config, SshEndpointSlug
from nbkp.disks.probing import volume_on
from nbkp.remote.endpoints import ResolvedEndpoints

CHOOSE_WITH = "--volume"
"""The option that leaves the drives of one host."""


def host_scripts(
    scripts: dict[SshEndpointSlug, str],
    config: Config,
    resolved: ResolvedEndpoints,
) -> list[HostScript]:
    """Return *scripts*, which are by host, with how to reach each host."""
    return [
        HostScript(host, script, volume_on(host, config, resolved))
        for host, script in scripts.items()
    ]
