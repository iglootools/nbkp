"""What every mount engine does, whichever way it mounts a volume."""

from collections.abc import Callable
from typing import Protocol

from nbkp.config import Volume
from nbkp.credentials import CredentialFn
from nbkp.mountengine.capabilities import MountCapabilities, MountToolCapabilities
from nbkp.mountengine.comparison import FieldCheck
from nbkp.mountengine.observation import MountObservation
from nbkp.mountengine.restore import FoundState, UmountGoal
from nbkp.mountengine.results import MountResult, UmountResult
from nbkp.remote.dispatch import VolumeCommandRunner
from nbkp.remote.endpoints import ResolvedEndpoints


class MountEngine(Protocol):
    """
    A way to unlock, mount, unmount and lock a volume, for the config of one volume.

    Callers work through it alone, so that how a system mounts a volume, and which
    system it is, stays inside the engine.
    """

    @property
    def encrypted(self) -> bool:
        """Return whether the volume is unlocked before it is mounted."""
        ...

    def mount(
        self,
        volume: Volume,
        resolved_endpoints: ResolvedEndpoints,
        passphrase_fn: CredentialFn,
        *,
        on_found: Callable[[FoundState], None],
        run: VolumeCommandRunner,
    ) -> MountResult:
        """
        Unlock and mount *volume*, doing nothing to one already mounted.

        *on_found* gets the state it is in before anything is changed. When it is
        called more than once, only the first call says how the volume was found.
        A failure is a result: only a programming error is raised.
        """
        ...

    def umount(
        self,
        volume: Volume,
        resolved_endpoints: ResolvedEndpoints,
        *,
        goal: UmountGoal,
        run: VolumeCommandRunner,
    ) -> UmountResult:
        """
        Unmount and lock *volume*, as far as *goal* asks.

        A goal with nothing to undo does not contact the host. A failure is a result:
        only a programming error is raised.
        """
        ...

    def check(
        self,
        volume: Volume,
        resolved_endpoints: ResolvedEndpoints,
        *,
        tools: MountToolCapabilities | None,
        observation: MountObservation | None,
        run: VolumeCommandRunner,
    ) -> MountCapabilities:
        """
        Read the state of *volume*, and what its host is set up to do with it.

        *tools* are the ones known to be on the host, ``None`` when not probed. The
        state is taken from *observation* when there is one, rather than probed again.
        """
        ...

    def compare(
        self,
        volume: Volume,
        resolved_endpoints: ResolvedEndpoints,
        *,
        run: VolumeCommandRunner,
    ) -> tuple[FieldCheck, ...] | None:
        """
        Compare *volume* with what the config says of it, changing nothing.

        ``None`` when its drive or its disk image is not attached. Raises
        :class:`~nbkp.mountengine.errors.DeviceProbeError` when it cannot be read.
        """
        ...

    def effective_path(
        self,
        volume: Volume,
        resolved_endpoints: ResolvedEndpoints,
        *,
        run: VolumeCommandRunner,
    ) -> str | None:
        """
        Return where *volume* is or will be mounted, ``None`` when that is not known.

        Raises :class:`~nbkp.mountengine.errors.DeviceProbeError` when the state
        cannot be read.
        """
        ...
