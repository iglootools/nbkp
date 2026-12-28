"""Tests for `hosts setup-script`."""

import hashlib
import json
import subprocess
from pathlib import Path

import pytest

from nbkp.clipboard import ClipboardError
from nbkp.mountengine.udisks.auth import UdisksFeature, generate_polkit_rules
from nbkp.paste import UploadError
from tests.fakes import FakeCommandRunner, completed
from tests.fixtures.hosts_cli import invoke_hosts, two_hosts

_UPLOAD = ("setup-script", "--host", "nas", "--upload")


def test_the_script_is_for_the_chosen_host(tmp_path: Path) -> None:
    result = invoke_hosts(tmp_path, two_hosts(), "setup-script", "--host", "nas")

    assert result.exit_code == 0, result.output
    assert result.stdout.startswith("#!/bin/sh\n")
    rules = generate_polkit_rules({"alice": [UdisksFeature.DISK_IMAGE]})
    assert rules.strip() in result.stdout


def test_a_file_holds_the_script_of_one_host(tmp_path: Path) -> None:
    """Run as one, two scripts would give a host what the other one needs."""
    result = invoke_hosts(tmp_path, two_hosts(), "setup-script")

    assert result.exit_code == 2
    assert result.stdout == ""
    assert "nas" in result.stderr


def test_a_terminal_shows_the_script_of_every_host(tmp_path: Path) -> None:
    result = invoke_hosts(tmp_path, two_hosts(), "setup-script", is_terminal=True)

    assert result.exit_code == 0, result.output
    local, nas = result.stdout.split("nas ─")
    assert local.startswith("localhost ─")
    for shown in (local, nas):
        assert "#!/bin/sh\n" in shown
        assert "\nmain\n" in shown


@pytest.mark.parametrize(
    "args",
    [("--copy", "--clipboard"), ("--copy", "--upload"), ("--encrypt",)],
)
def test_a_script_goes_one_way(tmp_path: Path, args: tuple[str, ...]) -> None:
    result = invoke_hosts(tmp_path, two_hosts(), "setup-script", *args)
    assert result.exit_code == 2


def test_copies_the_script_to_each_host(tmp_path: Path) -> None:
    run = FakeCommandRunner()
    result = invoke_hosts(tmp_path, two_hosts(), "setup-script", "--copy", run=run)

    assert result.exit_code == 0, result.output
    assert result.stdout.splitlines() == [
        "sudo sh ~/nbkp-setup.sh",
        "ssh -t nas 'sudo sh nbkp-setup.sh'",
    ]
    script = invoke_hosts(
        tmp_path,
        two_hosts(),
        "setup-script",
        "--host",
        "nas",
    ).stdout
    [local, nas] = run.calls
    assert local.endpoint is None
    assert nas.endpoint is not None
    assert nas.stdin == script
    assert nas.cmd == ["sh", "-c", 'umask 077 && cat >"$HOME/nbkp-setup.sh"']


@pytest.mark.parametrize(
    "failure",
    [completed(1, stderr="No space left"), OSError("No space left")],
)
def test_a_failed_copy_is_reported(
    tmp_path: Path,
    failure: subprocess.CompletedProcess[str] | OSError,
) -> None:
    run = FakeCommandRunner().on("sh", returns=failure)
    args = ("--host", "nas", "--copy")
    human = invoke_hosts(tmp_path, two_hosts(), "setup-script", *args, run=run)
    assert human.exit_code == 1
    assert human.stdout == ""
    assert (
        "copy the script to nas: No space left. Without --copy, the script"
        in human.stderr
    )
    as_json = invoke_hosts(
        tmp_path,
        two_hosts(),
        "setup-script",
        *args,
        "-o",
        "json",
        run=run,
    )
    assert json.loads(as_json.stdout)["error"]["reason"] == "copy-failed"


def test_an_upload_gives_a_command_that_checks_the_download(
    tmp_path: Path,
) -> None:
    uploaded: list[str] = []

    def upload(content: str) -> str:
        uploaded.append(content)
        return "https://paste.test/ABC.txt"

    result = invoke_hosts(tmp_path, two_hosts(), *_UPLOAD, upload=upload)

    assert result.exit_code == 0, result.output
    script = invoke_hosts(
        tmp_path,
        two_hosts(),
        "setup-script",
        "--host",
        "nas",
    ).stdout
    assert uploaded == [script]
    digest = hashlib.sha256(script.encode()).hexdigest()
    [command] = result.stdout.splitlines()
    assert command == (
        'f=$(mktemp) && curl -fsSL https://paste.test/ABC.txt -o "$f"'
        f' && echo "{digest}  $f" | sha256sum -c - && sudo sh "$f"'
    )


def test_an_upload_can_hide_the_script_from_the_service(tmp_path: Path) -> None:
    uploaded: list[str] = []

    def upload(content: str) -> str:
        uploaded.append(content)
        return "https://paste.test/ABC.txt"

    result = invoke_hosts(
        tmp_path,
        two_hosts(),
        *_UPLOAD,
        "--encrypt",
        upload=upload,
    )

    assert result.exit_code == 0, result.output
    [content] = uploaded
    assert "polkit" not in content
    key = result.stdout.partition("pass:")[2].partition(" ")[0]
    assert len(key) == 64
    assert key not in content


def test_an_upload_gives_a_command_for_each_host(tmp_path: Path) -> None:
    addresses = iter(["https://paste.test/A.txt", "https://paste.test/B.txt"])

    result = invoke_hosts(
        tmp_path,
        two_hosts(),
        "setup-script",
        "--upload",
        upload=lambda _: next(addresses),
    )

    assert result.exit_code == 0, result.output
    [local, nas] = result.stdout.splitlines()
    assert "A.txt" in local
    assert "B.txt" in nas
    assert "on localhost:" in result.stderr
    assert "on nas:" in result.stderr


@pytest.mark.parametrize("output", ["human", "json"])
def test_a_failed_upload_is_reported(tmp_path: Path, output: str) -> None:
    def upload(_content: str) -> str:
        message = "HTTP 503"
        raise UploadError(message)

    result = invoke_hosts(
        tmp_path,
        two_hosts(),
        *_UPLOAD,
        "-o",
        output,
        upload=upload,
    )

    assert result.exit_code == 1
    if output == "json":
        assert json.loads(result.stdout)["error"]["reason"] == "upload-failed"
    else:
        assert result.stdout == ""
        assert "HTTP 503. Without --upload, the script" in result.stderr


class TestClipboard:
    _ARGS = ("--host", "nas", "--clipboard")

    def test_copies_the_script(self, tmp_path: Path) -> None:
        copied: list[str] = []
        result = invoke_hosts(
            tmp_path,
            two_hosts(),
            "setup-script",
            *self._ARGS,
            copy_to_clipboard=copied.append,
        )

        assert result.exit_code == 0, result.output
        args = ("--host", "nas")
        printed = invoke_hosts(tmp_path, two_hosts(), "setup-script", *args).stdout
        assert copied == [printed]
        assert result.stdout == "cat >nbkp-setup.sh\nsudo sh nbkp-setup.sh\n"

    def test_holds_the_script_of_one_host(self, tmp_path: Path) -> None:
        result = invoke_hosts(tmp_path, two_hosts(), "setup-script", "--clipboard")
        assert result.exit_code == 2

    @pytest.mark.parametrize("output", ["human", "json"])
    def test_a_failure_is_reported(self, tmp_path: Path, output: str) -> None:
        def copy_to_clipboard(_content: str) -> None:
            message = "no clipboard was found"
            raise ClipboardError(message)

        result = invoke_hosts(
            tmp_path,
            two_hosts(),
            "setup-script",
            *self._ARGS,
            "-o",
            output,
            copy_to_clipboard=copy_to_clipboard,
        )

        assert result.exit_code == 1
        if output == "json":
            error = json.loads(result.stdout)["error"]
            assert error["reason"] == "clipboard-failed"
        else:
            assert result.stdout == ""
            assert "no clipboard was found. Without --clipboard, the" in result.stderr
