"""
Exporting the backup graph as a picture, or its replay as a video, with a browser.

The page of :func:`nbkp.ordering.output.render_html_graph` exports itself. This opens
it in a browser without a window, and gets the result back. The browser takes its
commands from a pipe (``--remote-debugging-pipe``), so no port is opened, and nbkp
needs no library to talk to it.
"""

import base64
import json
import os
import subprocess
import threading
from collections.abc import Callable, Generator, Iterator, Mapping
from contextlib import contextmanager
from enum import StrEnum, auto
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import IO

from pydantic import TypeAdapter

from nbkp.remote.dispatch import WhichFn

_BROWSERS = (
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    "google-chrome",
    "google-chrome-stable",
    "microsoft-edge",
    "brave-browser",
    "chromium",
    "chromium-browser",
)
"""The browsers that can do it, those that always write MP4 before Chromium."""

_ANSWER_SECONDS = 30
"""How long the browser may take to start, or to answer anything but the recording."""

_OBJECT = TypeAdapter(dict[str, object])

_END = b"\0"
"""What ends each message, in both directions."""


class ExportProblem(StrEnum):
    """Why the page gave no picture or video."""

    NO_BROWSER = auto()
    BROWSER_STOPPED = auto()
    """It ended, or did not answer in time and was stopped."""
    NOTHING_TO_PLAY = auto()
    """No sync is enabled."""
    NO_MP4 = auto()
    """This browser cannot write MP4."""
    PAGE_FAILED = auto()


class ExportError(Exception):
    """The graph was not exported; *detail* is what the browser said, if anything."""

    def __init__(self, problem: ExportProblem, detail: str = "") -> None:
        """Build the error from the *problem* and what the browser said."""
        super().__init__(f"{problem}: {detail}" if detail else str(problem))
        self.problem = problem
        self.detail = detail


type RecordRunFn = Callable[[str, WhichFn], bytes]
"""Returns the video of the replay in a page, with a browser that it looks up."""


type DrawGraphFn = Callable[[str, WhichFn], str]
"""Returns the picture of the graph in a page, with a browser that it looks up."""


def draw_graph(page: str, which: WhichFn) -> str:
    """
    Return the graph in *page* as an SVG picture.

    Raises :class:`ExportError` when it cannot be done.
    """
    with _open_page(page, which) as evaluate:
        picture = evaluate("exportPicture()", _ANSWER_SECONDS)
    if not isinstance(picture, str):
        raise ExportError(ExportProblem.PAGE_FAILED)
    return picture


def record_run(page: str, which: WhichFn) -> bytes:
    """
    Return the replay in *page* as an MP4 video, which takes as long as the video lasts.

    Raises :class:`ExportError` when it cannot be done.
    """
    with _open_page(page, which) as evaluate:
        match evaluate("videoSeconds()", _ANSWER_SECONDS):
            case int() | float() as length if length > 0:
                video = evaluate("exportVideo()", length * 2 + _ANSWER_SECONDS)
            case _:
                raise ExportError(ExportProblem.NOTHING_TO_PLAY)
    if not isinstance(video, str):
        raise ExportError(ExportProblem.NO_MP4)
    return base64.b64decode(video)


type _EvaluateFn = Callable[[str, float], object]
"""Returns the value of an expression in the page, within a number of seconds."""


@contextmanager
def _open_page(page: str, which: WhichFn) -> Generator[_EvaluateFn]:
    browser = next(
        (path for name in _BROWSERS if (path := which(name)) is not None),
        None,
    )
    if browser is None:
        raise ExportError(ExportProblem.NO_BROWSER)
    # The page names what is backed up: the directory is for this user alone.
    with TemporaryDirectory(prefix="nbkp-", ignore_cleanup_errors=True) as directory:
        path = Path(directory) / "backup-graph.html"
        path.write_text(page, encoding="utf-8")
        with _open_browser(browser, Path(directory)) as session:
            yield _load_page(session, path.as_uri())


class _Session:
    """The commands to a browser, and its answers."""

    def __init__(self, process: subprocess.Popen[bytes], errors: Path) -> None:
        self._process = process
        self._errors = errors
        self._last_id = 0

    def call(
        self,
        method: str,
        params: Mapping[str, object],
        *,
        session_id: str | None = None,
        seconds: float = _ANSWER_SECONDS,
    ) -> dict[str, object]:
        """Send a command, and return its result."""
        self._last_id += 1
        message = {
            "id": self._last_id,
            "method": method,
            "params": params,
            **({"sessionId": session_id} if session_id is not None else {}),
        }
        # A read has no timeout of its own: stopping the browser ends it.
        timer = threading.Timer(seconds, self._process.kill)
        timer.start()
        try:
            answer = self._exchange(message)
        except OSError as e:
            raise self._stopped() from e
        finally:
            timer.cancel()
        if "error" in answer:
            raise ExportError(
                ExportProblem.PAGE_FAILED,
                json.dumps(answer["error"]),
            )
        return _OBJECT.validate_python(answer["result"])

    def _exchange(self, message: Mapping[str, object]) -> dict[str, object]:
        to_browser, from_browser = _pipes_of(self._process)
        to_browser.write(json.dumps(message).encode() + _END)
        to_browser.flush()
        # The browser also tells what happens in it, which has no such ID.
        for received in _read_messages(from_browser):
            if received.get("id") == message["id"]:
                return received
        raise self._stopped()

    def _stopped(self) -> ExportError:
        lines = self._errors.read_text(encoding="utf-8", errors="replace").splitlines()
        return ExportError(
            ExportProblem.BROWSER_STOPPED,
            lines[-1] if lines else "",
        )


def _pipes_of(process: subprocess.Popen[bytes]) -> tuple[IO[bytes], IO[bytes]]:
    if process.stdin is None or process.stdout is None:
        message = "the browser was started without its pipes"
        raise RuntimeError(message)
    return process.stdin, process.stdout


def _read_messages(pipe: IO[bytes]) -> Iterator[dict[str, object]]:
    """Yield each message of *pipe*, until its other end closes."""
    received = bytearray()
    # A video is one message of many megabytes, so only the new part is searched.
    while chunk := os.read(pipe.fileno(), 1 << 20):
        *ended, rest = chunk.split(_END)
        for part in ended:
            yield _OBJECT.validate_json(bytes(received + part))
            received.clear()
        received += rest


@contextmanager
def _open_browser(browser: str, directory: Path) -> Generator[_Session]:
    errors = directory / "errors.log"
    # The browser reads its commands from file descriptor 3, and answers on 4.
    with (
        errors.open("wb") as stderr,
        subprocess.Popen(
            [
                "/bin/sh",
                "-c",
                'exec "$0" "$@" 3<&0 4>&1 </dev/null >/dev/null',
                browser,
                "--headless=new",
                "--remote-debugging-pipe",
                f"--user-data-dir={directory / 'profile'}",
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-background-networking",
                "--disable-component-update",
                "--disable-sync",
                "about:blank",
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=stderr,
        ) as process,
    ):
        try:
            yield _Session(process, errors)
        finally:
            process.kill()


def _load_page(session: _Session, url: str) -> _EvaluateFn:
    # An empty page first: a tab opened on the URL starts as one, which says that it is
    # loaded before the graph is.
    target = session.call("Target.createTarget", {"url": "about:blank"})["targetId"]
    attached = session.call(
        "Target.attachToTarget",
        {"targetId": target, "flatten": True},
    )
    session_id = str(attached["sessionId"])

    def evaluate(expression: str, seconds: float) -> object:
        result = session.call(
            "Runtime.evaluate",
            {
                "expression": expression,
                "awaitPromise": True,
                "returnByValue": True,
            },
            session_id=session_id,
            seconds=seconds,
        )
        if "exceptionDetails" in result:
            raise ExportError(
                ExportProblem.PAGE_FAILED,
                json.dumps(result["exceptionDetails"]),
            )
        return _OBJECT.validate_python(result["result"]).get("value")

    session.call("Page.navigate", {"url": url}, session_id=session_id)
    evaluate(_PAGE_IS_LOADED, _ANSWER_SECONDS)
    return evaluate


_PAGE_IS_LOADED = (
    'new Promise((resolve) => document.readyState === "complete" ? resolve()'
    ' : addEventListener("load", () => resolve()))'
)
