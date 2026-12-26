"""Tests for what the macOS engines share: the time limit, and the macOS version."""

import subprocess
import time

import pytest

from nbkp.config import LocalVolume
from nbkp.mountengine.capabilities import MountToolCapabilities
from nbkp.mountengine.engines import probe_mount_tools
from nbkp.mountengine.macos import limited_command
from tests.fakes import FakeCommandRunner, completed
from tests.mountengine._macos import FakeMac

_VOLUME = LocalVolume(slug="docs", path="/Volumes/docs")


def _run(cmd: list[str], timeout_s: int, stdin: str = "") -> tuple[int, str, str]:
    result = subprocess.run(
        limited_command(cmd, timeout_s),
        input=stdin,
        capture_output=True,
        text=True,
        check=False,
    )
    return result.returncode, result.stdout, result.stderr


class TestLimitedCommand:
    def test_passes_on_stdin_output_and_exit_status(self) -> None:
        script = "cat; echo problem >&2; exit 3"
        assert _run(["sh", "-c", script], 30, "secret") == (3, "secret", "problem\n")

    def test_stops_a_command_that_waits(self) -> None:
        started = time.monotonic()

        code, _, _ = _run(["sleep", "30"], 1)

        assert code == 128 + 15
        assert time.monotonic() - started < 10


class TestProbeMacosTools:
    def _probe(self, version: str) -> MountToolCapabilities:
        mac = FakeMac(FakeCommandRunner().on("sw_vers", returns=completed(0, version)))
        return probe_mount_tools(
            {"apfs", "disk-image"},
            _VOLUME,
            {},
            run=mac,
            which=lambda name: f"/usr/sbin/{name}",
        )

    @pytest.mark.parametrize(
        ("version", "supported"),
        [("27.3.1\n", True), ("26.0\n", True), ("15.7\n", False), ("", None)],
    )
    def test_compares_the_major_version(
        self,
        version: str,
        *,
        supported: bool | None,
    ) -> None:
        tools = self._probe(version)

        assert tools.has_diskutil is True
        assert tools.macos_supported is supported

    def test_a_host_without_diskutil_is_asked_nothing_more(self) -> None:
        mac = FakeMac()

        tools = probe_mount_tools(
            {"apfs"},
            _VOLUME,
            {},
            run=mac,
            which=lambda _: None,
        )

        assert tools == MountToolCapabilities(has_diskutil=False)
        assert mac.commands.commands == []
