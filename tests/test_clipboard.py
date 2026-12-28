"""Tests for copying to the clipboard."""

import pyperclip
import pytest

from nbkp.clipboard import ClipboardError, copy_to_clipboard


def test_a_machine_without_a_clipboard_is_reported() -> None:
    def copy(_content: str) -> None:
        message = "Pyperclip could not find a copy/paste mechanism"
        raise pyperclip.PyperclipException(message)

    with pytest.raises(ClipboardError, match="wl-clipboard, xclip or xsel"):
        copy_to_clipboard("text", copy=copy)
