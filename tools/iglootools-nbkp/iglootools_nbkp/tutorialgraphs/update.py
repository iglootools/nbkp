"""Making the graphs that are missing or outdated, and showing them in the tutorials."""

import subprocess
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from iglootools_nbkp.tutorialgraphs.check import ProblemKind, find_problem_of
from iglootools_nbkp.tutorialgraphs.media import NoAttachmentError, upload_video
from iglootools_nbkp.tutorialgraphs.sections import (
    Layout,
    compute_digest,
    read_sections,
    replace_section,
)


@dataclass(frozen=True)
class Graph:
    """A backup graph, as a picture and as the video of a run."""

    picture: str
    video: bytes


type ExportFn = Callable[[Path], Graph]
"""Exports the graph of the config in a directory."""

type UploadFn = Callable[[str, bytes], str]
"""Uploads the video of a config, and returns its URL."""

type UpdateError = NoAttachmentError | OSError | subprocess.SubprocessError


@dataclass(frozen=True)
class Update:
    """The graph of *config* is to be made, for *tutorials*."""

    config: str
    tutorials: tuple[Path, ...]


@dataclass(frozen=True)
class UpdateResult:
    """How *update* went: *video* is where the new one plays, unless *error* is set."""

    update: Update
    video: str = ""
    error: UpdateError | None = None


def export_graph(config: Path) -> Graph:
    """Draw and record the graph of *config*, which takes as long as the video."""
    with TemporaryDirectory() as directory:
        picture, video = Path(directory) / "graph.svg", Path(directory) / "graph.mp4"
        for output, file in (("svg", picture), ("mp4", video)):
            subprocess.run(
                [
                    *("nbkp", "ordering", "graph", "--config", str(config)),
                    *("--output", output, "--file", str(file)),
                ],
                check=True,
                capture_output=True,
                text=True,
            )
        return Graph(picture.read_text(encoding="utf-8"), video.read_bytes())


def unknown_configs(layout: Layout, configs: Collection[str]) -> list[str]:
    """Return those of *configs* that no tutorial shows, or that do not exist."""
    known = {update.config for update in plan_updates(layout, (), force=True)}
    return sorted(set(configs) - known)


def plan_updates(
    layout: Layout,
    configs: Collection[str],
    *,
    force: bool,
) -> list[Update]:
    """
    Return the graphs to make: those of *configs*, or of every tutorial without any.

    Without *force*, those that are up to date are left out.
    """
    shown = [
        (path, section)
        for path in layout.tutorial_files()
        for section in read_sections(path.read_text(encoding="utf-8"))
        if not configs or section.config in configs
    ]
    problems = [
        (section.config, find_problem_of(layout, section)) for _, section in shown
    ]
    to_make = {
        config
        for config, problem in problems
        if problem is not ProblemKind.UNKNOWN_CONFIG and (force or problem is not None)
    }
    return [
        Update(
            config,
            tuple(
                dict.fromkeys(
                    path for path, section in shown if section.config == config
                ),
            ),
        )
        for config in sorted(to_make)
    ]


def update_all(
    layout: Layout,
    updates: Sequence[Update],
    *,
    on_start: Callable[[Update], None],
    on_end: Callable[[UpdateResult], None],
    export: ExportFn = export_graph,
    upload: UploadFn = upload_video,
) -> list[UpdateResult]:
    """
    Make each graph in turn, and show it in its tutorials as soon as it is uploaded.

    One that fails does not stop the others, and those that are done are up to date when
    it is run again. They are recorded one at a time: a busy computer drops frames.
    """

    def update_one(update: Update) -> UpdateResult:
        on_start(update)
        result = _update(layout, update, export, upload)
        on_end(result)
        return result

    return [update_one(update) for update in updates]


def _update(
    layout: Layout,
    update: Update,
    export: ExportFn,
    upload: UploadFn,
) -> UpdateResult:
    config = layout.configs / update.config
    try:
        digest = compute_digest(config)
        graph = export(config)
        video = upload(update.config, graph.video)
        layout.pictures.mkdir(parents=True, exist_ok=True)
        layout.picture(update.config).write_text(graph.picture, encoding="utf-8")
        for tutorial in update.tutorials:
            text = tutorial.read_text(encoding="utf-8")
            tutorial.write_text(
                replace_section(text, update.config, digest, video),
                encoding="utf-8",
            )
    except (NoAttachmentError, OSError, subprocess.SubprocessError) as error:
        return UpdateResult(update, error=error)
    else:
        return UpdateResult(update, video)
