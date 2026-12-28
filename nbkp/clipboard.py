"""Copy a text to the clipboard of the machine nbkp runs on."""

from collections.abc import Callable

lazy import pyperclip

type ClipboardFn = Callable[[str], None]
"""Copies a text to the clipboard."""


class ClipboardError(Exception):
    """There is no clipboard that nbkp can write to."""


def copy_to_clipboard(content: str, *, copy: ClipboardFn | None = None) -> None:
    """
    Replace what the clipboard holds with *content*, with *copy* or else pyperclip.

    Raises :class:`ClipboardError` when there is no clipboard, as over SSH, or when
    Linux lacks the program that writes to it.
    """
    try:
        (copy or pyperclip.copy)(content)
    except pyperclip.PyperclipException as e:
        message = (
            "no clipboard was found. On Linux, it takes a desktop session, and"
            " wl-clipboard, xclip or xsel"
        )
        raise ClipboardError(message) from e
