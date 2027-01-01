"""What is wrong with the graphs of the tutorials, read from the files alone."""

from collections.abc import Iterator
from dataclasses import dataclass
from enum import StrEnum, auto
from pathlib import Path

from iglootools_nbkp.tutorialgraphs.sections import (
    Layout,
    Section,
    compute_digest,
    linked_configs,
    read_sections,
)


class ProblemKind(StrEnum):
    """What is wrong."""

    NO_GRAPH = auto()
    """The tutorial shows no graph at all."""
    NO_SECTION = auto()
    """It goes through a config whose graph it does not show."""
    UNKNOWN_CONFIG = auto()
    """It has a section for a config that does not exist."""
    NOT_MADE = auto()
    """The section is there, without its picture or its video."""
    OUTDATED = auto()
    """The config changed since they were made."""
    UNUSED_PICTURE = auto()
    """No tutorial shows it."""
    NOT_INDEXED = auto()
    """The index of the tutorials does not link to it."""
    NO_TUTORIAL = auto()
    """No tutorial goes through this config."""


@dataclass(frozen=True)
class Problem:
    """One thing wrong, in the file *path*, with the graph of *config* if it is one."""

    kind: ProblemKind
    path: Path
    config: str = ""


def find_problems(layout: Layout) -> list[Problem]:
    """Return what is wrong in every tutorial, and with the pictures."""
    tutorials = {
        path: path.read_text(encoding="utf-8") for path in layout.tutorial_files()
    }
    index = (layout.tutorials / "README.md").read_text(encoding="utf-8")
    shown = {
        section.config for text in tutorials.values() for section in read_sections(text)
    }
    return [
        *(
            problem
            for path, text in tutorials.items()
            for problem in _problems_of(layout, path, text)
        ),
        *(
            Problem(ProblemKind.NOT_INDEXED, path)
            for path in tutorials
            if f"]({path.name})" not in index
        ),
        *(
            Problem(ProblemKind.UNUSED_PICTURE, path)
            for path in sorted(layout.pictures.glob("*"))
            if path.stem not in shown
        ),
        *(
            Problem(ProblemKind.NO_TUTORIAL, path, path.name)
            for path in sorted(layout.configs.iterdir())
            if layout.has_config(path.name) and path.name not in shown
        ),
    ]


def find_problem_of(layout: Layout, section: Section) -> ProblemKind | None:
    """Return what is wrong with the graph that *section* shows, if anything."""
    if not layout.has_config(section.config):
        return ProblemKind.UNKNOWN_CONFIG
    elif (
        section.digest is None
        or section.video is None
        or not layout.picture(section.config).is_file()
    ):
        return ProblemKind.NOT_MADE
    elif section.digest != compute_digest(layout.configs / section.config):
        return ProblemKind.OUTDATED
    else:
        return None


def _problems_of(layout: Layout, path: Path, text: str) -> Iterator[Problem]:
    sections = read_sections(text)
    missing = linked_configs(text) - {section.config for section in sections}
    if not sections and not missing:
        yield Problem(ProblemKind.NO_GRAPH, path)
    for config in sorted(missing):
        yield Problem(ProblemKind.NO_SECTION, path, config)
    for section in sections:
        kind = find_problem_of(layout, section)
        if kind is not None:
            yield Problem(kind, path, section.config)
