"""Asking whether MEGA can be reached, when rclone's answer does not tell."""

import re
from dataclasses import dataclass, field

from nbkp.config import RemoteVolume, Volume
from nbkp.remote.dispatch import VolumeCommandRunner
from nbkp.remote.endpoints import ResolvedEndpoints

_MEGA_URL = "https://g.api.mega.co.nz/cs"

NO_ANSWER = re.compile(
    r"dial tcp|no such host|i/o timeout|connection re(fused|set)|no route to host"
    r"|network is unreachable|TLS handshake timeout|deadline exceeded"
    r"|timeout awaiting response headers"
    r"|Client\.Timeout|Bad Gateway|Service Unavailable|Gateway Timeout",
)
"""How rclone, or the Go library under it, words that nobody answered."""


def reach_command(url: str = _MEGA_URL) -> list[str]:
    """
    Return the command that asks for the page at *url*, with rclone.

    rclone is there anyway, unlike curl, and goes through the same proxy as its syncs.
    MEGA's address answers with no list of files, so the command fails either way: only
    its message tells whether somebody answered.
    """
    return [
        *("rclone", "lsf", "--config", "/dev/null", "--http-url", url),
        *("--contimeout", "10s", "--timeout", "20s"),
        *("--retries", "1", "--low-level-retries", "1"),
        ":http:",
    ]


@dataclass(frozen=True)
class MegaReachability:
    """Whether MEGA answers each host, asked once a host."""

    url: str = _MEGA_URL
    _answers: dict[str | None, bool] = field(default_factory=dict[str | None, bool])

    def answers(
        self,
        volume: Volume,
        resolved_endpoints: ResolvedEndpoints,
        run: VolumeCommandRunner,
    ) -> bool:
        """
        Return whether MEGA answers the host of *volume*.

        Raises what *run* does when that host cannot be reached.
        """
        host = (
            resolved_endpoints[volume.slug].server.slug
            if isinstance(volume, RemoteVolume)
            else None
        )
        if host not in self._answers:
            result = run(
                reach_command(self.url),
                volume,
                resolved_endpoints,
                idempotent=True,
            )
            self._answers[host] = not NO_ANSWER.search(result.stdout + result.stderr)
        return self._answers[host]
