"""
Fake command and rsync runners, injected where production passes the real ones.

Tests hand these to the ``run`` / ``run_command`` / ``rsync`` parameters, or
to a whole command through :func:`fake_runtime`, instead of patching
``subprocess`` or the SSH transport by import path, so moving a helper
between modules does not break them.
"""

import subprocess
from collections.abc import Mapping, Sequence
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NoReturn

from pydantic import SecretStr

from nbkp.clipboard import ClipboardFn
from nbkp.cliwiring.runtime import BecomeFn, Runtime
from nbkp.config import Config, RsyncSyncConfig, Volume
from nbkp.credentials import CommandFn, PromptFn
from nbkp.ordering.browser import DrawGraphFn, RecordRunFn
from nbkp.paste import UploadFn
from nbkp.remote.dispatch import VolumeCommandRunner, WhichFn
from nbkp.remote.endpoints import ResolvedEndpoint, ResolvedEndpoints
from nbkp.runlock import RunLockFn
from nbkp.sync.modes import RsyncRunner
from tests._marked_places import answer

type Response = subprocess.CompletedProcess[str] | Exception


def completed(
    returncode: int = 0,
    stdout: str = "",
    stderr: str = "",
) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess([], returncode, stdout, stderr)


@dataclass(frozen=True)
class CommandCall:
    cmd: list[str]
    volume: Volume
    stdin: str | None
    endpoint: ResolvedEndpoint | None
    """Where a remote volume's command was routed (``None`` for a local one)."""
    idempotent: bool = False
    """Whether the caller declared the command safe to retry."""


@dataclass(frozen=True)
class _Rule:
    prefix: tuple[str, ...]
    volume: str | None
    responses: list[Response]

    def matches(self, cmd: list[str], volume: Volume) -> bool:
        return tuple(cmd[: len(self.prefix)]) == self.prefix and (
            self.volume is None or self.volume == volume.slug
        )


@dataclass(frozen=True)
class FakeCommandRunner:
    """
    A :class:`~nbkp.remote.dispatch.VolumeCommandRunner` answering from a script.

    Each rule maps a command prefix (``("ls",)``, ``("btrfs", "subvolume")``),
    optionally restricted to one volume slug, to a response, or to a list of
    responses consumed in order (the last one repeats).  The first matching
    rule wins; unmatched commands succeed with empty output, ``uname -s`` with
    Linux, ``lsblk --json`` with no drives, and the looks at the places of a volume
    with an id for each (:mod:`tests._marked_places`).  An ``Exception``
    response is raised, like a transport failure.
    """

    rules: list[_Rule] = field(default_factory=list[_Rule])
    calls: list[CommandCall] = field(default_factory=list[CommandCall])

    def on(
        self,
        *prefix: str,
        returns: Response | list[Response],
        volume: str | None = None,
    ) -> FakeCommandRunner:
        responses = returns if isinstance(returns, list) else [returns]
        self.rules.append(_Rule(prefix, volume, responses))
        return self

    def __call__(
        self,
        cmd: list[str],
        volume: Volume,
        resolved_endpoints: ResolvedEndpoints,
        *,
        stdin: str | None = None,
        idempotent: bool = False,
    ) -> subprocess.CompletedProcess[str]:
        self.calls.append(
            CommandCall(
                cmd,
                volume,
                stdin,
                resolved_endpoints.get(volume.slug),
                idempotent,
            ),
        )
        response = self._response_for(cmd, volume)
        if isinstance(response, Exception):
            raise response
        else:
            return response

    def _response_for(self, cmd: list[str], volume: Volume) -> Response:
        rule = next((r for r in self.rules if r.matches(cmd, volume)), None)
        match rule:
            case None if cmd[:2] == ["lsblk", "--json"]:
                return completed(stdout='{"blockdevices": []}')
            case None if cmd == ["uname", "-s"]:
                return completed(stdout="Linux\n")
            case None:
                return answer(cmd) or completed()
            case _Rule(responses=[only]):
                return only
            case _:
                return rule.responses.pop(0)

    @property
    def commands(self) -> list[list[str]]:
        return [c.cmd for c in self.calls]

    def commands_starting_with(self, *prefix: str) -> list[list[str]]:
        return [c for c in self.commands if tuple(c[: len(prefix)]) == prefix]


@dataclass(frozen=True)
class FakeRsync:
    """
    A :class:`~nbkp.sync.modes.RsyncRunner` returning *responses* in order.

    The last response repeats; records each call's sync slug and keyword
    arguments. *streamed*, when set, is handed to the ``on_output`` callback, as
    rsync's live output would be.
    """

    responses: list[Response] = field(default_factory=lambda: [completed(0, "done\n")])
    streamed: str = ""
    calls: list[tuple[str, dict[str, Any]]] = field(
        default_factory=list[tuple[str, dict[str, Any]]],
    )

    def __call__(
        self,
        sync: RsyncSyncConfig,
        config: Config,  # noqa: ARG002 -- RsyncRunner's signature
        **kwargs: Any,  # noqa: ANN401 -- run_rsync's keywords, recorded as given
    ) -> subprocess.CompletedProcess[str]:
        self.calls.append((sync.slug, kwargs))
        on_output = kwargs.get("on_output")
        if self.streamed and on_output is not None:
            on_output(self.streamed)
        response = (
            self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        )
        if isinstance(response, Exception):
            raise response
        else:
            return response

    @property
    def synced(self) -> list[str]:
        return [slug for slug, _ in self.calls]

    @property
    def last_kwargs(self) -> dict[str, Any]:
        return self.calls[-1][1]


FIXED_NOW = datetime(2026, 3, 6, 14, 30, tzinfo=UTC)
"""The time a :func:`fake_runtime` clock reads, which names snapshots."""


class BodyError(Exception):
    """Raised inside a ``with`` block to check that its cleanup still runs."""


class UnexpectedCommandError(AssertionError):
    """A fake was asked to run *command*, which the test did not expect."""

    def __init__(self, command: list[str]) -> None:
        super().__init__(f"unexpected command: {command}")
        self.command = command


def _no_credential_command(command: list[str]) -> subprocess.CompletedProcess[str]:
    raise UnexpectedCommandError(command)


def refuse_rsync(
    sync: RsyncSyncConfig,
    config: Config,  # noqa: ARG001 -- RsyncRunner's signature
    **kwargs: Any,  # noqa: ANN401, ARG001 -- run_rsync's keywords
) -> subprocess.CompletedProcess[str]:
    """Fail the test: an :class:`~nbkp.sync.modes.RsyncRunner` that must not run."""
    raise UnexpectedCommandError(["rsync", f"<{sync.slug}>"])


def refuse_volume_command(
    cmd: list[str],
    volume: Volume,  # noqa: ARG001 -- VolumeCommandRunner's signature
    resolved_endpoints: ResolvedEndpoints,  # noqa: ARG001 -- likewise
    *,
    stdin: str | None = None,  # noqa: ARG001 -- likewise
    idempotent: bool = False,  # noqa: ARG001 -- likewise
) -> subprocess.CompletedProcess[str]:
    """Fail the test on any command: a VolumeCommandRunner that must not run."""
    raise UnexpectedCommandError(cmd)


class UnexpectedPromptError(AssertionError):
    """A fake runtime was asked to prompt for a passphrase the test did not expect."""

    def __init__(self, passphrase_id: str) -> None:
        super().__init__(f"unexpected passphrase prompt: {passphrase_id}")


def _no_prompt(passphrase_id: str) -> SecretStr:
    raise UnexpectedPromptError(passphrase_id)


def _no_clipboard(content: str) -> None:
    message = f"unexpected copy of {len(content)} characters to the clipboard"
    raise AssertionError(message)


def _no_drawing(_page: str, _which: WhichFn) -> str:
    message = "unexpected drawing of the backup graph"
    raise AssertionError(message)


def _no_recording(_page: str, _which: WhichFn) -> bytes:
    message = "unexpected recording of the backup graph"
    raise AssertionError(message)


def _no_upload(content: str) -> str:
    message = f"unexpected upload of {len(content)} characters"
    raise AssertionError(message)


def _no_become(command: Sequence[str], _environ: Mapping[str, str]) -> NoReturn:
    raise UnexpectedCommandError([*command])


OWN_PROGRAM = "/opt/my tools/nbkp"
"""Where a fake runtime says that nbkp is: a path that has to be quoted."""


@dataclass(frozen=True)
class FakeRunLock:
    """
    A run lock that is always free, recording the path of each lock taken.

    A :data:`~nbkp.runlock.RunLockFn`.
    """

    paths: list[Path] = field(default_factory=list[Path])

    def __call__(self, path: Path) -> AbstractContextManager[None]:
        self.paths.append(path)
        return nullcontext()


_NOWHERE = Path("/nonexistent-nbkp-test")
"""Under it, the paths a fake runtime searches for a config: none exists."""


def fake_runtime(
    *,
    run: VolumeCommandRunner | None = None,
    which: WhichFn | None = None,
    rsync: RsyncRunner | None = None,
    environ: Mapping[str, str] | None = None,
    run_credential_command: CommandFn | None = None,
    prompt_credential: PromptFn | None = None,
    local_user: str = "backup",
    home: Path = _NOWHERE / "home",
    run_lock: RunLockFn | None = None,
    upload: UploadFn | None = None,
    copy_to_clipboard: ClipboardFn | None = None,
    draw_graph: DrawGraphFn | None = None,
    record_run: RecordRunFn | None = None,
    is_terminal: bool = False,
    become: BecomeFn | None = None,
    platform: str = "linux",
) -> Runtime:
    """
    Return a :class:`~nbkp.cliwiring.runtime.Runtime` touching nothing real.

    Unless given: hosts answered by an empty :class:`FakeCommandRunner`
    (every command succeeds with no output), every tool on the
    orchestrator's ``PATH``, a :class:`FakeRsync`, a clock stopped at
    :data:`FIXED_NOW` on Linux, an empty environment, a home and platform
    config directories that do not exist (so the config search never finds
    the developer's), a :class:`FakeRunLock`, and no credential command or
    passphrase prompt (calling either fails the test).  Pass it to
    ``CliRunner().invoke(app, args, obj=...)``.
    """
    return Runtime(
        run=run if run is not None else FakeCommandRunner(),
        which=which if which is not None else (lambda tool: f"/usr/bin/{tool}"),
        rsync=rsync if rsync is not None else FakeRsync(),
        clock=lambda: FIXED_NOW,
        platform=platform,
        environ=environ if environ is not None else {},
        home=lambda: home,
        user_config_dir=lambda app: str(_NOWHERE / "user-config" / app),
        site_config_dir=lambda app: str(_NOWHERE / "site-config" / app),
        run_credential_command=run_credential_command or _no_credential_command,
        prompt_credential=prompt_credential or _no_prompt,
        local_user=lambda: local_user,
        upload=upload or _no_upload,
        copy_to_clipboard=copy_to_clipboard or _no_clipboard,
        draw_graph=draw_graph or _no_drawing,
        record_run=record_run or _no_recording,
        is_terminal=lambda: is_terminal,
        own_program=lambda: OWN_PROGRAM,
        become=become or _no_become,
        run_lock=run_lock if run_lock is not None else FakeRunLock(),
    )
