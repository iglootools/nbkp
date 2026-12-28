"""The throwaway host and drive that the ``nbkp chaos`` commands share."""

import shutil
from collections.abc import Mapping
from enum import StrEnum, auto
from pathlib import Path
from typing import Self

from pydantic import BaseModel, ConfigDict

from nbkp.backup.pipeline import BackupPorts
from nbkp.chaos.faults import FAULTS, Verdict, verify
from nbkp.chaos.host import start_host, stop_host
from nbkp.chaos.lab import Lab, create_lab
from nbkp.chaos.layouts import HostKind, Layout
from nbkp.config import resolve_xdg_dir
from nbkp.sync import RunOptions

_STATE_FILE = "state.json"


class SetupErrorKind(StrEnum):
    """Why a command cannot do what it is asked to."""

    ALREADY_STARTED = auto()
    NOT_STARTED = auto()
    ALREADY_BROKEN = auto()
    NOT_BROKEN = auto()
    NEEDS_VM = auto()
    NOT_ENCRYPTED = auto()


class SetupError(RuntimeError):
    """A command does not fit the state that the others left."""

    def __init__(self, kind: SetupErrorKind) -> None:
        """Build the error from its kind."""
        super().__init__(kind)
        self.kind = kind


def chaos_dir(environ: Mapping[str, str], home: Path) -> Path:
    """Return the only folder that ``nbkp chaos`` writes to."""
    state = resolve_xdg_dir(environ, "XDG_STATE_HOME", home / ".local" / "state")
    return state / "nbkp" / "chaos"


class Setup(BaseModel):
    """What was started, and what is broken about it."""

    model_config = ConfigDict(frozen=True)

    folder: Path
    on: HostKind
    layout: Layout
    fault: str | None = None

    @classmethod
    def load(cls, folder: Path) -> Self:
        """
        Return the one in *folder*.

        Raises :class:`SetupError` (``NOT_STARTED``) when there is none.
        """
        try:
            return cls.model_validate_json((folder / _STATE_FILE).read_bytes())
        except FileNotFoundError as e:
            raise SetupError(SetupErrorKind.NOT_STARTED) from e

    def save(self) -> Self:
        """Write it to its folder, for the next command."""
        text = self.model_dump_json(indent=2)
        (self.folder / _STATE_FILE).write_text(f"{text}\n", encoding="utf-8")
        return self

    def _with_fault(self, name: str | None) -> Self:
        return self.model_copy(update={"fault": name}).save()

    @classmethod
    def start(
        cls,
        folder: Path,
        on: HostKind,
        layout: Layout,
        options: RunOptions,
        ports: BackupPorts,
    ) -> Self:
        """
        Start a host, make a drive there, and back up to it once.

        Nothing is left of it when that fails.
        """
        if (folder / _STATE_FILE).exists():
            raise SetupError(SetupErrorKind.ALREADY_STARTED)
        if layout.needs_own_kernel and on is HostKind.DOCKER:
            raise SetupError(SetupErrorKind.NEEDS_VM)
        folder.mkdir(parents=True)
        # Saved first, so that `stop` can remove what an interrupted start leaves.
        setup = cls(folder=folder, on=on, layout=layout).save()
        try:
            create_lab(start_host(on, folder), folder, layout, options, ports)
        except BaseException:
            setup.stop()
            raise
        return setup

    def cause(self, name: str, lab: Lab) -> Self:
        """Cause the fault *name*. One at a time, for nbkp to have one thing to say."""
        if self.fault is not None:
            raise SetupError(SetupErrorKind.ALREADY_BROKEN)
        if not FAULTS[name].applies_to(self.layout):
            raise SetupError(SetupErrorKind.NOT_ENCRYPTED)
        # First, so that `repair` can undo what an interruption leaves half done.
        broken = self._with_fault(name)
        FAULTS[name].cause(lab)
        return broken

    def verify(self, lab: Lab) -> Verdict:
        """Run a backup, and return whether nbkp took it as it should."""
        return verify(lab, self.fault)

    def repair(self, lab: Lab) -> Self:
        """Undo the fault."""
        if self.fault is None:
            raise SetupError(SetupErrorKind.NOT_BROKEN)
        FAULTS[self.fault].repair(lab)
        return self._with_fault(None)

    def stop(self) -> None:
        """Remove the host, the drive and the folder."""
        stop_host(self.on)
        shutil.rmtree(self.folder)
