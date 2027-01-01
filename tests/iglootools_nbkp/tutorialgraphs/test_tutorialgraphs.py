"""Tests for `iglootools-nbkp tutorial-graphs`: what is out of date, and its update."""

import json
import subprocess
from collections.abc import Sequence
from pathlib import Path

import pytest
from iglootools_nbkp.tutorialgraphs import shipping
from iglootools_nbkp.tutorialgraphs.check import Problem, ProblemKind, find_problems
from iglootools_nbkp.tutorialgraphs.media import NoAttachmentError, upload_video
from iglootools_nbkp.tutorialgraphs.sections import (
    Layout,
    compute_digest,
    read_sections,
)
from iglootools_nbkp.tutorialgraphs.update import (
    Graph,
    Update,
    UpdateResult,
    plan_updates,
    unknown_configs,
    update_all,
)

_VIDEO = "https://github.com/user-attachments/assets/0a1b-2c"
_TUTORIAL = """\
# Photos

Download [the config](../config-examples/photos/).

<!-- BEGIN BACKUP GRAPH: photos -->
<!-- END BACKUP GRAPH: photos -->

The end.
"""


@pytest.fixture
def layout(tmp_path: Path) -> Layout:
    """Return documents with one tutorial, whose graph is not made yet."""
    layout = Layout(tmp_path)
    layout.tutorials.mkdir()
    (layout.tutorials / "README.md").write_text("- [photos.md](photos.md)\n")
    (layout.tutorials / "photos.md").write_text(_TUTORIAL)
    _write_config(layout, "photos", "syncs: {a: 1, b: 2}\n")
    return layout


def _write_config(layout: Layout, name: str, content: str) -> None:
    (layout.configs / name).mkdir(parents=True, exist_ok=True)
    (layout.configs / name / "syncs.yaml").write_text(content)


def _export(config: Path) -> Graph:
    return Graph(f"<svg>{config.name}</svg>\n", b"video")


def _update(layout: Layout, *, force: bool = False) -> list[UpdateResult]:
    return update_all(
        layout,
        plan_updates(layout, (), force=force),
        on_start=lambda _: None,
        on_end=lambda _: None,
        export=_export,
        upload=lambda _config, _video: _VIDEO,
    )


def _kinds(layout: Layout) -> list[ProblemKind]:
    return [problem.kind for problem in find_problems(layout)]


class TestUpdate:
    def test_makes_the_graph_and_shows_it(self, layout: Layout) -> None:
        assert _kinds(layout) == [ProblemKind.NOT_MADE]

        _update(layout)

        text = (layout.tutorials / "photos.md").read_text()
        assert "(../images/backup-graphs/photos.svg)" in text
        assert f"\n<{_VIDEO}>\n" in text
        assert text.endswith("<!-- END BACKUP GRAPH: photos -->\n\nThe end.\n")
        assert layout.picture("photos").read_text() == "<svg>photos</svg>\n"
        assert _kinds(layout) == []

    def test_makes_only_what_changed_unless_forced(self, layout: Layout) -> None:
        _update(layout)

        assert plan_updates(layout, (), force=False) == []
        assert plan_updates(layout, (), force=True) == [
            Update("photos", (layout.tutorials / "photos.md",)),
        ]

        _write_config(layout, "photos", "syncs: {a: 1, b: 3}\n")
        assert _kinds(layout) == [ProblemKind.OUTDATED]
        _update(layout)
        assert _kinds(layout) == []

    def test_makes_only_the_configs_it_is_given(self, layout: Layout) -> None:
        assert plan_updates(layout, ["other"], force=True) == []
        assert unknown_configs(layout, ["photos", "other"]) == ["other"]

    def test_failure_leaves_its_tutorial_and_does_not_stop_the_next(
        self,
        layout: Layout,
    ) -> None:
        _write_config(layout, "videos", "syncs: {}\n")
        (layout.tutorials / "videos.md").write_text(
            _TUTORIAL.replace("photos", "videos"),
        )

        def upload(config: str, _video: bytes) -> str:
            if config == "photos":
                raise subprocess.CalledProcessError(1, "gh", stderr="no network")
            return _VIDEO

        results = update_all(
            layout,
            plan_updates(layout, (), force=False),
            on_start=lambda _: None,
            on_end=lambda _: None,
            export=_export,
            upload=upload,
        )

        assert [(r.update.config, r.error is None) for r in results] == [
            ("photos", False),
            ("videos", True),
        ]
        assert (layout.tutorials / "photos.md").read_text() == _TUTORIAL
        assert [u.config for u in plan_updates(layout, (), force=False)] == ["photos"]


class TestDigest:
    @pytest.mark.parametrize(
        ("content", "same"),
        [
            pytest.param("# why\nsyncs:\n  a: 1\n  b: 2\n", True, id="formatting"),
            pytest.param("syncs: {a: 1, b: 3}\n", False, id="value"),
            # The graph is drawn in the order of the config.
            pytest.param("syncs: {b: 2, a: 1}\n", False, id="order"),
        ],
    )
    def test_follows_what_the_config_says(
        self,
        layout: Layout,
        content: str,
        *,
        same: bool,
    ) -> None:
        before = compute_digest(layout.configs / "photos")
        _write_config(layout, "photos", content)
        assert (compute_digest(layout.configs / "photos") == before) is same


class TestFindProblems:
    def test_tutorial_without_a_section_or_a_config(self, layout: Layout) -> None:
        linking, plain = layout.tutorials / "linking.md", layout.tutorials / "plain.md"
        linking.write_text("[config](../config-examples/photos/disks.yaml)\n")
        plain.write_text("# Nothing\n")
        _update(layout)

        assert find_problems(layout) == [
            Problem(ProblemKind.NO_SECTION, linking, "photos"),
            Problem(ProblemKind.NO_GRAPH, plain),
            Problem(ProblemKind.NOT_INDEXED, linking),
            Problem(ProblemKind.NOT_INDEXED, plain),
        ]

    def test_missing_video_and_picture(self, layout: Layout) -> None:
        _update(layout)
        tutorial = layout.tutorials / "photos.md"
        made = tutorial.read_text()

        tutorial.write_text(made.replace(f"<{_VIDEO}>", ""))
        assert _kinds(layout) == [ProblemKind.NOT_MADE]

        tutorial.write_text(made)
        layout.picture("photos").unlink()
        assert _kinds(layout) == [ProblemKind.NOT_MADE]

    def test_config_that_was_renamed(self, layout: Layout) -> None:
        _update(layout)
        (layout.configs / "photos").rename(layout.configs / "pictures")
        tutorial = layout.tutorials / "photos.md"
        tutorial.write_text(tutorial.read_text().replace("examples/photos", "x/photos"))

        assert _kinds(layout) == [ProblemKind.UNKNOWN_CONFIG, ProblemKind.NO_TUTORIAL]
        assert plan_updates(layout, (), force=True) == []

    def test_config_without_a_tutorial(self, layout: Layout) -> None:
        _update(layout)
        _write_config(layout, "videos", "syncs: {}\n")

        assert find_problems(layout) == [
            Problem(ProblemKind.NO_TUTORIAL, layout.configs / "videos", "videos"),
        ]

    def test_picture_that_no_tutorial_shows(self, layout: Layout) -> None:
        _update(layout)
        layout.picture("old").write_text("<svg/>")

        assert find_problems(layout) == [
            Problem(ProblemKind.UNUSED_PICTURE, layout.picture("old")),
        ]


class _FakeGitHub:
    """Takes the commands of gh, with an issue for each of *titles*."""

    def __init__(self, titles: Sequence[str], body: str = _VIDEO) -> None:
        self.titles = list(titles)
        self.body = body
        self.attached: list[tuple[str, str, bytes]] = []

    def __call__(self, arguments: Sequence[str]) -> str:
        match arguments:
            case ["issue", "list", *_]:
                issues = enumerate(self.titles, 1)
                return json.dumps([{"number": n, "title": t} for n, t in issues])
            case ["issue", "create", *_]:
                self.titles.append(arguments[arguments.index("--title") + 1])
                return f"https://github.com/o/r/issues/{len(self.titles)}\n"
            case ["issue", "comment", issue, *_, path]:
                video = Path(path)
                self.attached.append((issue, video.name, video.read_bytes()))
                return f"https://github.com/o/r/issues/{issue}#issuecomment-77\n"
            case ["api", endpoint, *_]:
                assert endpoint.endswith("/issues/comments/77")
                return self.body
            case _:
                raise AssertionError(arguments)


class TestUploadVideo:
    @pytest.mark.parametrize(
        ("titles", "issue"),
        [
            pytest.param(["photos-old", "photos"], "2", id="its-issue"),
            pytest.param(["photos-old"], "2", id="new-issue"),
        ],
    )
    def test_attaches_to_the_issue_of_the_config(
        self,
        titles: list[str],
        issue: str,
    ) -> None:
        github = _FakeGitHub(titles)

        assert upload_video("photos", b"video", github) == _VIDEO
        assert github.attached == [(issue, "photos.mp4", b"video")]
        assert github.titles == ["photos-old", "photos"]

    def test_comment_without_a_video(self) -> None:
        with pytest.raises(NoAttachmentError):
            upload_video("photos", b"video", _FakeGitHub(["photos"], body=""))


class TestShipping:
    @pytest.mark.parametrize(
        ("branch", "status", "expected"),
        [
            pytest.param("main\n", "", None, id="clean-main"),
            pytest.param("feat/x\n", "", shipping.Obstacle.OTHER_BRANCH, id="branch"),
            pytest.param(
                "main\n",
                " M a\n",
                shipping.Obstacle.UNCOMMITTED_CHANGES,
                id="changes",
            ),
        ],
    )
    def test_obstacles(
        self,
        branch: str,
        status: str,
        expected: shipping.Obstacle | None,
    ) -> None:
        def run(command: Sequence[str], _directory: Path) -> str:
            return branch if command[1] == "branch" else status

        assert shipping.find_obstacle(Path(), run) is expected

    def test_commits_only_the_graphs(self, layout: Layout) -> None:
        root = layout.docs

        def git(*arguments: str) -> str:
            return shipping.run_command(
                ["git", "-c", "user.name=a", "-c", "user.email=a@b", *arguments],
                root,
            )

        def run(command: Sequence[str], _directory: Path) -> str:
            return git(*command[1:])

        git("init", "--quiet")
        git("add", ".")
        git("commit", "--quiet", "--message", "start")
        (root / "notes.md").write_text("mine")
        _update(layout)
        shipping.commit(root, layout, ["photos"], run)

        assert git("show", "--name-only", "--format=%s").split("\n\n")[1].split() == [
            "images/backup-graphs/photos.svg",
            "tutorials/photos.md",
        ]
        assert git("status", "--porcelain") == "?? notes.md\n"


def test_reads_what_an_update_wrote(layout: Layout) -> None:
    _update(layout)
    [section] = read_sections((layout.tutorials / "photos.md").read_text())
    assert section.video == _VIDEO
    assert section.digest == compute_digest(layout.configs / "photos")
