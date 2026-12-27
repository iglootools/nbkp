"""
Upload a text to dpaste.com, for another host to download it without an account.

dpaste.com was chosen as it needs no login to upload or download, gives the text back
as it was, and deletes it after a time that the upload sets.
"""

import re
import time
import urllib.parse
import urllib.request
from collections.abc import Callable
from http.client import HTTPException

SERVICE = "dpaste.com"
EXPIRY_DAYS = 1

_API = f"https://{SERVICE}/api/v2/"
_ITEM = re.compile(rf"https://{re.escape(SERVICE)}/[A-Za-z0-9]+")
_TIMEOUT_S = 30
_MAX_REPLY = 1000

type UploadFn = Callable[[str], str]
"""Uploads a text, and returns the address to download it from."""


class UploadError(Exception):
    """The text could not be uploaded."""


def upload_text(content: str) -> str:
    """
    Make *content* public for :data:`EXPIRY_DAYS`, and return its address.

    Raises :class:`UploadError` when the service refuses it or cannot be reached. It is
    not tried again: the user can run the command again, or do without.
    """
    fields = {"content": content, "expiry_days": EXPIRY_DAYS, "syntax": "bash"}
    request = urllib.request.Request(
        _API,
        data=urllib.parse.urlencode(fields).encode(),
        headers={"User-Agent": "nbkp"},
    )
    try:
        with urllib.request.urlopen(request, timeout=_TIMEOUT_S) as reply:  # noqa: S310 -- the same
            answer = reply.read(_MAX_REPLY)
    except (OSError, HTTPException) as e:
        raise UploadError(str(e)) from e
    # The service asks for no more than a request per second.
    time.sleep(1)
    return download_address(answer)


def download_address(answer: bytes) -> str:
    """
    Return the address of the text in the *answer* to an upload.

    Raises :class:`UploadError` when it holds anything else: the address ends up in a
    command that the user runs as root.
    """
    url = answer.decode(errors="replace").strip()
    if _ITEM.fullmatch(url) is None:
        message = "unexpected answer"
        raise UploadError(message)
    return f"{url}.txt"
