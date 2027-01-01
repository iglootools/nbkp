"""Asking whether MEGA can be reached, when rclone's answer does not tell."""

import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field

from nbkp.config import RemoteVolume, Volume
from nbkp.remote.dispatch import VolumeCommandRunner
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.syncengine.service import NO_ANSWER

_MEGA_URL = "https://g.api.mega.co.nz/cs"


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


HEALTH_CHECK_FOLDER = ".nbkp-health-check"
"""The folder that a check creates and deletes. Every sync leaves out such a name."""


@dataclass(frozen=True)
class MegaReachability:
    """Whether MEGA answers each host and each gateway, asked once of each."""

    url: str = _MEGA_URL
    _answers: dict[tuple[str | None, str | None], bool] = field(
        default_factory=dict[tuple[str | None, str | None], bool],
    )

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
        return self._remember(
            (_host_of(volume, resolved_endpoints), None),
            lambda: run(
                reach_command(self.url),
                volume,
                resolved_endpoints,
                idempotent=True,
            ),
        )

    def answers_through(
        self,
        gateway: str,
        volume: Volume,
        resolved_endpoints: ResolvedEndpoints,
        write: Callable[[], subprocess.CompletedProcess[str]],
    ) -> bool:
        """
        Return whether MEGA answers the gateway at *gateway*, on some other machine.

        *write* creates and deletes a folder through it, from the host of *volume*. The
        gateway answers anything less from memory.
        """
        return self._remember((_host_of(volume, resolved_endpoints), gateway), write)

    def _remember(
        self,
        asked: tuple[str | None, str | None],
        ask: Callable[[], subprocess.CompletedProcess[str]],
    ) -> bool:
        if asked not in self._answers:
            result = ask()
            self._answers[asked] = not NO_ANSWER.search(result.stdout + result.stderr)
        return self._answers[asked]


def _host_of(volume: Volume, resolved_endpoints: ResolvedEndpoints) -> str | None:
    return (
        resolved_endpoints[volume.slug].server.slug
        if isinstance(volume, RemoteVolume)
        else None
    )
