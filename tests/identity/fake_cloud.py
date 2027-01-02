"""A cloud service for the tests of the ids, in memory."""

from subprocess import CompletedProcess
from uuid import UUID

from nbkp.config import Volume
from nbkp.remote.dispatch import VolumeCommandRunner
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.sentinel import parse_sentinel
from tests.fakes import completed

_NOT_FOUND = completed(3, stderr="directory not found")


def _nothing(
    cmd: list[str],
    volume: Volume,
    resolved_endpoints: ResolvedEndpoints,
    *,
    stdin: str | None = None,
    idempotent: bool = False,
) -> CompletedProcess[str]:
    """Fail, as the drives are not what the tests of the cloud folders are about."""
    del cmd, volume, resolved_endpoints, stdin, idempotent
    return completed(1)


class FakeCloud:
    """
    Stands for rclone, with the files of each folder of the remote ``cloud``.

    The remote itself is always there. Mutable by necessity, as a service is: the tests
    change what it holds, and whether it answers.
    """

    def __init__(
        self,
        folders: dict[str, dict[str, str]] | None = None,
        *,
        offline: bool = False,
        others: VolumeCommandRunner = _nothing,
    ) -> None:
        """Start with *folders*, and run every other command with *others*."""
        self.folders = folders if folders is not None else {}
        self.offline = offline
        self.others = others

    def __call__(
        self,
        cmd: list[str],
        volume: Volume,
        resolved_endpoints: ResolvedEndpoints,
        *,
        stdin: str | None = None,
        idempotent: bool = False,
    ) -> CompletedProcess[str]:
        place = next((i for i, a in enumerate(cmd) if a.startswith("cloud:")), None)
        if place is None:
            return self.others(
                cmd,
                volume,
                resolved_endpoints,
                stdin=stdin,
                idempotent=idempotent,
            )
        if self.offline:
            return completed(1, stderr="dial tcp: no such host")
        path = cmd[place].removeprefix("cloud:")
        folder, _, name = path.rpartition("/")
        match cmd[place - 1]:
            case "list" if path == "":
                return completed()
            case "list" if path in self.folders:
                names = self.folders[path]
                return completed(stdout="".join(f"{name}\n" for name in names))
            case "read" if name in self.folders.get(folder, {}):
                return completed(stdout=self.folders[folder][name])
            case "create":
                lines = "".join(f"{line}\n" for line in cmd[place + 1 :])
                self.folders.setdefault(folder, {})[name] = lines
                return completed()
            case _:
                return _NOT_FOUND

    def id_of(self, folder: str, name: str = ".nbkp-dst") -> UUID | None:
        """Return the id that the sentinel *name* of *folder* has, if any."""
        text = self.folders.get(folder, {}).get(name)
        content = parse_sentinel(text) if text is not None else None
        return content.id if content is not None else None
