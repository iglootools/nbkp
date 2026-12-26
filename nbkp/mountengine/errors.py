"""The errors the mount engines raise."""


class DeviceProbeError(Exception):
    """
    A read-only device probe failed, so the device state is unknown.

    Raised instead of returning ``None`` so that "the probe failed" is not
    mistaken for "the container is locked" (which would, e.g., make umount
    skip the lock step on a drive that is in fact unlocked).
    """

    def __init__(self, command: str, returncode: int, stderr: str) -> None:
        """Build the error from the failed probe command, its exit status and stderr."""
        super().__init__(f"{command} failed (exit {returncode}): {stderr}".rstrip())
        self.command = command
        self.returncode = returncode
        self.stderr = stderr
