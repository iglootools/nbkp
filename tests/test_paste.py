"""Tests for the upload of a text."""

import pytest

from nbkp.paste import UploadError, download_address


def test_the_address_is_that_of_the_text_itself() -> None:
    answer = b"https://dpaste.com/94LPV82HA\n"
    assert download_address(answer) == "https://dpaste.com/94LPV82HA.txt"


@pytest.mark.parametrize(
    "answer",
    [
        b"",
        b"<html>Too many requests</html>",
        b"http://dpaste.com/94LPV82HA",
        b"https://dpaste.com.evil.test/94LPV82HA",
        b"https://dpaste.com/94LPV82HA; reboot",
        b"https://dpaste.com/94LPV82HA\nreboot",
    ],
)
def test_anything_else_is_refused(answer: bytes) -> None:
    """It would be part of a command to run as root."""
    with pytest.raises(UploadError):
        download_address(answer)
