"""Writing to the files that describe the drives, which people keep editing."""

import shutil
from collections.abc import Callable, Mapping
from pathlib import Path

from nbkp.yamledit import YamlEditError

type EditTextFn = Callable[[str], str]
"""Returns the text of a file once edited."""


class DisksFileError(Exception):
    """
    The file at *path* cannot be written, and is as it was.

    *written* are those that were changed before it.
    """

    def __init__(
        self,
        path: Path,
        cause: Exception,
        written: tuple[Path, ...] = (),
    ) -> None:
        """Build the error from the file, what went wrong, and what was done before."""
        super().__init__(f"{path}: {cause}")
        self.path = path
        self.written = written


def rewrite_files(edits: Mapping[Path, EditTextFn]) -> None:
    """
    Replace what each file holds by what its edit makes of it.

    None is written unless all can be edited. Raises :class:`DisksFileError`.
    """
    texts = [(path, _edited(path, edit)) for path, edit in edits.items()]
    for done, (path, text) in enumerate(texts):
        try:
            _replace(path, text)
        except OSError as e:
            written = tuple(earlier for earlier, _ in texts[:done])
            raise DisksFileError(path, e, written) from e


def create_file(path: Path, text: str) -> None:
    """
    Create the file at *path*, and its directory if there is none.

    Raises :class:`DisksFileError`, also when there is such a file.
    """
    try:
        path.parent.mkdir(exist_ok=True)
        with path.open("x", encoding="utf-8") as file:
            file.write(text)
    except OSError as e:
        raise DisksFileError(path, e) from e


def _edited(path: Path, edit: EditTextFn) -> str:
    try:
        return edit(path.read_bytes().decode())
    except (OSError, UnicodeDecodeError, YamlEditError) as e:
        raise DisksFileError(path, e) from e


def _replace(path: Path, text: str) -> None:
    written = path.with_name(f"{path.name}.nbkp")
    written.write_bytes(text.encode())
    shutil.copymode(path, written)
    written.replace(path)
