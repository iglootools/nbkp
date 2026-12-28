"""What the ``nbkp chaos`` commands say. The faults are in tests/integration_remote."""

from collections.abc import Callable
from pathlib import Path

import pytest
from typer.testing import CliRunner, Result

from nbkp.chaos.faults import FAULTS, SUCCEEDS, Expectation, Verdict
from nbkp.chaos.lab import Reaction, config_dir
from nbkp.chaos.layouts import HostKind, Layout
from nbkp.chaos.output import format_verdict
from nbkp.chaos.setup import Setup, chaos_dir
from nbkp.cli import app
from nbkp.cliwiring.runtime import Runtime
from nbkp.config.testkit import config_show_config, write_config
from nbkp.preflight import VolumeErrorKind
from nbkp.sync import SyncOutcome

_REFUSED = Reaction(None, frozenset({VolumeErrorKind.DRIVE_MISMATCH}))
_BACKED_UP = Reaction(SyncOutcome.SUCCESS, frozenset())
_OTHER_REASON = Reaction(None, frozenset({VolumeErrorKind.UNLOCK_FAILED}))

type Chaos = Callable[..., Result]


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    return chaos_dir({"XDG_STATE_HOME": str(tmp_path)}, tmp_path)


@pytest.fixture
def chaos(tmp_path: Path) -> Chaos:
    runtime = Runtime(environ={"XDG_STATE_HOME": str(tmp_path)}, home=lambda: tmp_path)
    return lambda *args: CliRunner().invoke(app, ["chaos", *args], obj=runtime)


def _started(
    folder: Path,
    fault: str | None = None,
    layout: Layout = Layout.LUKS,
) -> Setup:
    config_dir(folder).mkdir(parents=True)
    write_config(config_dir(folder), config_show_config())
    return Setup(
        folder=folder,
        on=HostKind.DOCKER,
        layout=layout,
        fault=fault,
    ).save()


@pytest.mark.parametrize(
    ("expected", "reaction", "met"),
    [
        (FAULTS["relabel"].expected, _REFUSED, True),
        (FAULTS["relabel"].expected, _BACKED_UP, False),
        (FAULTS["relabel"].expected, _OTHER_REASON, False),
        (SUCCEEDS, _BACKED_UP, True),
        (SUCCEEDS, _REFUSED, False),
    ],
)
def test_the_ending_and_the_reason_both_count(
    expected: Expectation,
    reaction: Reaction,
    *,
    met: bool,
) -> None:
    assert expected.is_met_by(reaction) is met


def test_a_failed_verdict_says_what_was_expected() -> None:
    verdict = Verdict(FAULTS["relabel"].expected, _BACKED_UP, passed=False)

    report = str(format_verdict("relabel", verdict))

    assert report.startswith("✗ relabel")
    assert "nbkp: sync success" in report
    assert "expected: refuses to start (drive-mismatch)" in report


def test_every_fault_has_its_command(chaos: Chaos) -> None:
    assert all(chaos(name, "--help").exit_code == 0 for name in FAULTS)


@pytest.mark.parametrize("command", ["unplug", "verify", "repair", "stop"])
def test_nothing_is_started(chaos: Chaos, command: str) -> None:
    result = chaos(command)

    assert result.exit_code == 1
    assert "nbkp chaos start" in result.stderr


@pytest.mark.parametrize("command", ["start", "run"])
def test_a_second_setup_is_refused(chaos: Chaos, folder: Path, command: str) -> None:
    _started(folder)

    result = chaos(command)

    assert result.exit_code == 1
    assert "nbkp chaos stop" in result.stderr
    assert Setup.load(folder)


def test_a_layout_that_docker_cannot_have(chaos: Chaos, folder: Path) -> None:
    result = chaos("start", "--layout", "luks-lvm")

    assert result.exit_code == 1
    assert "--on vm" in result.stderr
    assert not folder.exists()


def test_one_fault_at_a_time(chaos: Chaos, folder: Path) -> None:
    _started(folder, fault="fill")

    result = chaos("unplug")

    assert result.exit_code == 1
    assert "nbkp chaos repair" in result.stderr
    assert Setup.load(folder).fault == "fill"


def test_nothing_to_repair(chaos: Chaos, folder: Path) -> None:
    _started(folder)

    result = chaos("repair")

    assert result.exit_code == 1
    assert "Nothing is broken" in result.stderr


def test_a_drive_without_encryption_has_no_passphrase(
    chaos: Chaos,
    folder: Path,
) -> None:
    _started(folder, layout=Layout.PLAIN)

    result = chaos("change-passphrase")

    assert result.exit_code == 1
    assert "no passphrase" in result.stderr
    assert Setup.load(folder).fault is None


def test_an_unknown_fault_is_refused_before_anything_starts(chaos: Chaos) -> None:
    result = chaos("run", "meteor")

    assert result.exit_code == 2
    assert "meteor" in result.output
