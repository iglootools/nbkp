"""Tests for what preflight reads of fscrypt on a host."""

import pytest

from nbkp.config import LocalVolume
from nbkp.mountengine.engines import probe_mount_tools
from tests.fakes import FakeCommandRunner, completed


@pytest.mark.parametrize(
    ("installed", "exit_code", "found"),
    [(True, 0, (True, True)), (True, 1, (True, False)), (False, 1, (False, None))],
)
def test_looks_for_the_program_and_its_settings(
    *,
    installed: bool,
    exit_code: int,
    found: tuple[bool, bool | None],
) -> None:
    run = FakeCommandRunner().on("test", returns=completed(exit_code))
    tools = probe_mount_tools(
        {"fscrypt"},
        LocalVolume(slug="docs", path="/srv/docs"),
        {},
        run=run,
        which=lambda _: "/usr/bin/fscrypt" if installed else None,
    )
    assert (tools.has_fscrypt, tools.fscrypt_set_up) == found
