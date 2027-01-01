"""Tests for the graph's picture and video, with a program in place of the browser."""

import base64
import sys
from pathlib import Path

import pytest

from nbkp.cli import app
from nbkp.config.testkit import write_config
from nbkp.ordering.browser import ExportError, ExportProblem, draw_graph, record_run
from nbkp.remote.dispatch import WhichFn
from tests.fakes import fake_runtime
from tests.fixtures.cli import runner
from tests.fixtures.config import two_volume_config

_VIDEO = bytes(range(256)) * 8192
"""Larger than what one read of a pipe returns."""

_BROWSER = """\
#!{python}
import base64, json, os, sys

ANSWERS = {answers}
received = b""
opened = "about:blank"
while chunk := os.read(3, 65536):
    received += chunk
    while b"\\0" in received:
        message, received = received.split(b"\\0", 1)
        message = json.loads(message)
        asked = message["params"].get("expression", message["method"])
        if asked == "Page.navigate":
            opened = message["params"]["url"]
        # The empty page that a tab starts as has none of the graph's functions.
        if asked.endswith("()") and not opened.startswith("file:"):
            sys.exit("the graph is not open")
        # Whether the page is loaded is the one expression that is no call by name.
        if asked.startswith("new Promise"):
            ANSWERS[asked] = {{"result": {{"result": {{}}}}}}
        if asked not in ANSWERS:
            print("first line", "no display", sep="\\n", file=sys.stderr)
            sys.exit(1)
        event = {{"method": "Target.targetCreated", "params": {{}}}}
        answer = {{"id": message["id"], **ANSWERS[asked]}}
        for sent in (event, answer):
            left = json.dumps(sent).encode() + b"\\0"
            while left:
                left = left[os.write(4, left):]
"""


def _value(value: object) -> dict[str, object]:
    return {"result": {"result": {"value": value}}}


def _browser(tmp_path: Path, **evaluated: object) -> WhichFn:
    """Return a lookup that finds a browser whose page evaluates to these values."""
    answers = {
        "Target.createTarget": {"result": {"targetId": "T"}},
        "Target.attachToTarget": {"result": {"sessionId": "S"}},
        "Page.navigate": {"result": {}},
        **{f"{name}()": _value(value) for name, value in evaluated.items()},
    }
    script = _BROWSER.format(python=sys.executable, answers=repr(answers))
    path = tmp_path / "browser"
    path.write_text(script, encoding="utf-8")
    path.chmod(0o755)
    return lambda tool: str(path) if tool == "chromium" else None


class TestDrawGraph:
    def test_returns_the_picture_the_page_makes(self, tmp_path: Path) -> None:
        which = _browser(tmp_path, exportPicture="<svg/>")

        assert draw_graph("<html>", which) == "<svg/>"

    def test_page_without_a_picture_is_an_error(self, tmp_path: Path) -> None:
        with pytest.raises(ExportError) as caught:
            draw_graph("<html>", _browser(tmp_path, exportPicture=None))

        assert caught.value.problem is ExportProblem.PAGE_FAILED


class TestRecordRun:
    def test_returns_the_video_the_page_makes(self, tmp_path: Path) -> None:
        video = base64.b64encode(_VIDEO).decode()
        which = _browser(tmp_path, videoSeconds=0.1, exportVideo=video)

        assert record_run("<html>", which) == _VIDEO

    @pytest.mark.parametrize(
        ("evaluated", "problem"),
        [
            ({"videoSeconds": 0}, ExportProblem.NOTHING_TO_PLAY),
            ({"videoSeconds": 1, "exportVideo": None}, ExportProblem.NO_MP4),
        ],
    )
    def test_page_without_a_video_says_why(
        self,
        tmp_path: Path,
        evaluated: dict[str, object],
        problem: ExportProblem,
    ) -> None:
        with pytest.raises(ExportError) as caught:
            record_run("<html>", _browser(tmp_path, **evaluated))

        assert caught.value.problem is problem

    def test_browser_that_stops_gives_its_last_message(self, tmp_path: Path) -> None:
        with pytest.raises(ExportError) as caught:
            record_run("<html>", _browser(tmp_path))

        assert caught.value.problem is ExportProblem.BROWSER_STOPPED
        assert caught.value.detail == "no display"

    def test_computer_without_a_browser_is_reported(self) -> None:
        with pytest.raises(ExportError) as caught:
            record_run("<html>", lambda _: None)

        assert caught.value.problem is ExportProblem.NO_BROWSER


class TestPictureCommand:
    def _args(self, tmp_path: Path, *options: str) -> list[str]:
        _, config = two_volume_config()
        path = str(write_config(tmp_path, config))
        return ["ordering", "graph", "-c", path, "-o", "svg", *options]

    def test_prints_the_picture(self, tmp_path: Path) -> None:
        result = runner.invoke(
            app,
            self._args(tmp_path),
            obj=fake_runtime(draw_graph=lambda _page, _which: "<svg/>"),
        )

        assert result.exit_code == 0, result.output
        assert result.stdout == "<svg/>\n"

    def test_writes_the_picture_to_the_file(self, tmp_path: Path) -> None:
        file = tmp_path / "graph.svg"

        result = runner.invoke(
            app,
            self._args(tmp_path, "-f", str(file)),
            obj=fake_runtime(draw_graph=lambda _page, _which: "<svg/>"),
        )

        assert result.exit_code == 0, result.output
        assert file.read_text(encoding="utf-8") == "<svg/>\n"

    def test_failure_is_an_error(self, tmp_path: Path) -> None:
        def fail(_page: str, _which: WhichFn) -> str:
            raise ExportError(ExportProblem.NO_BROWSER)

        result = runner.invoke(
            app,
            self._args(tmp_path),
            obj=fake_runtime(draw_graph=fail),
        )

        assert result.exit_code == 1
        assert result.stdout == ""
        assert "none was found" in result.stderr


class TestVideoCommand:
    def _args(self, tmp_path: Path, *options: str) -> list[str]:
        _, config = two_volume_config()
        path = str(write_config(tmp_path, config))
        return ["ordering", "graph", "-c", path, "-o", "mp4", *options]

    def test_writes_the_video_to_the_file(self, tmp_path: Path) -> None:
        file = tmp_path / "graph.mp4"

        result = runner.invoke(
            app,
            self._args(tmp_path, "-f", str(file)),
            obj=fake_runtime(record_run=lambda _page, _which: _VIDEO),
        )

        assert result.exit_code == 0, result.output
        assert result.stdout == ""
        assert file.read_bytes() == _VIDEO

    def test_needs_a_file(self, tmp_path: Path) -> None:
        result = runner.invoke(app, self._args(tmp_path), obj=fake_runtime())

        assert result.exit_code == 2
        assert "-f backup-graph.mp4" in result.stderr

    def test_file_in_no_directory_is_refused_before_recording(
        self,
        tmp_path: Path,
    ) -> None:
        args = self._args(tmp_path, "-f", str(tmp_path / "missing" / "graph.mp4"))

        result = runner.invoke(app, args, obj=fake_runtime())

        assert result.exit_code == 2
        assert "there is no directory" in result.stderr

    def test_file_that_cannot_be_written_is_an_error(self, tmp_path: Path) -> None:
        file = tmp_path / "graph.mp4"
        file.touch(mode=0o400)

        result = runner.invoke(
            app,
            self._args(tmp_path, "-f", str(file)),
            obj=fake_runtime(record_run=lambda _page, _which: _VIDEO),
        )

        assert result.exit_code == 1
        assert "cannot write" in result.stderr

    @pytest.mark.parametrize("problem", ExportProblem)
    def test_failure_leaves_the_file_as_it_was(
        self,
        tmp_path: Path,
        problem: ExportProblem,
    ) -> None:
        def fail(_page: str, _which: WhichFn) -> bytes:
            raise ExportError(problem, "[detail]")

        file = tmp_path / "graph.mp4"
        file.write_bytes(b"before")

        result = runner.invoke(
            app,
            self._args(tmp_path, "-f", str(file)),
            obj=fake_runtime(record_run=fail),
        )

        assert result.exit_code == 1
        assert "[detail]" in result.stderr
        assert file.read_bytes() == b"before"
