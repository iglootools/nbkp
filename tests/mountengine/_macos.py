"""What the tests of the macOS engines share: a Mac answering from a script."""

import plistlib
import subprocess
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field, replace

from pydantic import SecretStr

from nbkp.config import (
    ApfsMountConfig,
    DiskImageMountConfig,
    LocalVolume,
    VeraCryptMountConfig,
    Volume,
)
from nbkp.credentials import CredentialFn
from nbkp.mountengine.engines import engine_of
from nbkp.mountengine.macos import MacosEngine, limited_command
from nbkp.mountengine.macos_images import READS_TO_MISS
from nbkp.mountengine.restore import UMOUNT_AND_LOCK, FoundState, UmountGoal
from nbkp.mountengine.results import MountResult, UmountResult
from nbkp.remote.endpoints import ResolvedEndpoints
from tests.fakes import FakeCommandRunner, Response, completed

_PREFIX_LENGTH = len(limited_command([], 0))


@dataclass(frozen=True)
class FakeMac:
    """Answers the commands inside the time limit each one is run with."""

    commands: FakeCommandRunner = field(default_factory=FakeCommandRunner)
    registered: tuple[str, ...] = ("disk2s1", "disk4", "disk9")
    """The disks it knows, the first plugged in or attached first. Every image is on
    ``disk2s1``."""
    registered_before: Iterator[tuple[str, ...]] = field(
        default_factory=lambda: iter(()),
    )
    """What it knew before that, for each time it is asked."""

    def __call__(
        self,
        cmd: list[str],
        volume: Volume,
        resolved_endpoints: ResolvedEndpoints,
        *,
        stdin: str | None = None,
        idempotent: bool = False,
    ) -> subprocess.CompletedProcess[str]:
        assert cmd[:3] == limited_command([], 0)[:3], f"no time limit: {cmd}"
        assert stdin is not None, f"could read the terminal: {cmd}"
        asked = cmd[_PREFIX_LENGTH:]
        match asked[0]:
            case "/usr/bin/stat":
                return completed(stdout="disk2s1\n")
            case "ioreg":
                return plist(
                    [
                        {"IORegistryEntryID": 1},
                        *(
                            {"BSD Name": name, "IORegistryEntryID": number}
                            for number, name in enumerate(
                                next(self.registered_before, self.registered),
                                start=2,
                            )
                        ),
                    ],
                )
            case _:
                pass
        return self.commands(
            asked,
            volume,
            resolved_endpoints,
            stdin=stdin,
            idempotent=idempotent,
        )

    def changes(self) -> list[list[str]]:
        """Return the commands that reached the Mac, less those that only read."""
        return [
            cmd
            for cmd in self.commands.commands
            if cmd[0] not in {"test", "sh", "hdiutil", "/bin/dd"}
            and cmd[:2] != ["diskutil", "info"]
            and "--list" not in cmd
        ]


def plist(
    content: Mapping[str, object] | list[Mapping[str, object]],
) -> subprocess.CompletedProcess[str]:
    return completed(stdout=plistlib.dumps(content).decode())


def readings(
    image: str,
    *states: subprocess.CompletedProcess[str],
) -> list[Response]:
    """
    Return what `hdiutil info` answers while *image* goes through *states*.

    One that lacks the image is read several times, as nbkp does not believe it at once.
    """
    return [
        state
        for state in states
        for _ in range(1 if _lists(state, image) else READS_TO_MISS)
    ]


def _lists(state: subprocess.CompletedProcess[str], image: str) -> bool:
    listed = plistlib.loads(state.stdout.encode()) if state.returncode == 0 else {}
    return any(
        entity.get("dev-entry")
        for found in listed.get("images", [])
        if found.get("image-path") == image
        for entity in found.get("system-entities", [])
    )


def holding(
    volumes: Mapping[str, Mapping[str, object] | list[Mapping[str, object]]],
) -> FakeCommandRunner:
    """
    Build a Mac on which ``diskutil`` describes *volumes*, and no other device.

    A list describes a volume that changes, one read after the other.
    """
    commands = FakeCommandRunner()
    for device, info in volumes.items():
        states = info if isinstance(info, list) else [info]
        commands.on(
            *("diskutil", "info", "-plist", device),
            returns=[plist(state) for state in states],
        )
    return commands.on("diskutil", "info", returns=plist({}))


def macos_volume(
    mount: ApfsMountConfig | DiskImageMountConfig | VeraCryptMountConfig,
    path: str | None = None,
) -> LocalVolume:
    return LocalVolume(slug="docs", path=path, mount=mount)


def engine_for(volume: LocalVolume) -> MacosEngine:
    assert volume.mount is not None
    engine = engine_of(volume.mount)
    assert isinstance(engine, MacosEngine)
    return replace(engine, sleep=lambda _: None)


def mount(
    volume: LocalVolume,
    mac: FakeMac,
    passphrase_fn: CredentialFn = lambda _: SecretStr("secret"),
) -> tuple[MountResult, list[FoundState]]:
    found: list[FoundState] = []
    result = engine_for(volume).mount(
        volume,
        {},
        passphrase_fn,
        on_found=found.append,
        run=mac,
    )
    return result, found


def umount(
    volume: LocalVolume,
    mac: FakeMac,
    goal: UmountGoal = UMOUNT_AND_LOCK,
) -> UmountResult:
    return engine_for(volume).umount(volume, {}, goal=goal, run=mac)
