"""The configuration files of this machine that a sync needs, sent or not."""

from pathlib import Path

from nbkp.syncengine.service import RefusalKind, ServiceAnswer, ServiceState


class ConfigFileError(OSError):
    """A configuration file that a sync cannot use, or that must not be sent."""

    def __init__(self, kind: RefusalKind, path: str) -> None:
        """Say why the file at *path*, as the config names it, is not used."""
        super().__init__(f"{path}: {kind}")
        self.kind = kind
        self.path = path

    @property
    def answer(self) -> ServiceAnswer:
        """Return what a check of the sync's service says of it."""
        return ServiceAnswer(ServiceState.FILE_REFUSED, self.path, self.kind)


def check_config_file(path: str) -> None:
    """
    Check that the file at *path*, which may start with ``~``, can be read here.

    Raises :class:`ConfigFileError` when it cannot.
    """
    try:
        with Path(path).expanduser().open("rb"):
            pass
    except FileNotFoundError as e:
        raise ConfigFileError(RefusalKind.FILE_MISSING, path) from e
    except OSError as e:
        raise ConfigFileError(RefusalKind.FILE_UNREADABLE, path) from e


def read_config_file(path: str) -> str:
    """
    Return what the file at *path*, which may start with ``~``, holds, to send it.

    Raises :class:`ConfigFileError` when it is missing, or cannot be read as text.
    """
    check_config_file(path)
    try:
        # As bytes, so that its line endings stay as they are.
        content = Path(path).expanduser().read_bytes().decode()
    except (OSError, UnicodeDecodeError) as e:
        raise ConfigFileError(RefusalKind.FILE_UNREADABLE, path) from e
    # The shell that writes the copy cannot hold this character.
    if "\0" in content:
        raise ConfigFileError(RefusalKind.FILE_UNREADABLE, path)
    return content
