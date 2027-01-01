"""
The sections of the tutorials that show a backup graph, and what they were made from.

A section names its config, and has the digest of that config when its picture and video
were made. Comparing it with the config as it is now needs no browser and no network.
"""

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path

import yaml

_COMMAND = "iglootools-nbkp tutorial-graphs update"
_SECTION = re.compile(
    r"<!-- BEGIN BACKUP GRAPH: (?P<config>[\w-]+)"
    r"(?: \(config: (?P<digest>[0-9a-f]+), by: [^)]*\))? -->\n"
    r"(?P<body>.*?)"
    r"<!-- END BACKUP GRAPH: (?P=config) -->",
    re.DOTALL,
)
_VIDEO = re.compile(
    r"^<(https://github\.com/user-attachments/assets/[\w-]+)>$",
    re.MULTILINE,
)
_CONFIG_LINK = re.compile(r"\]\(\.\./config-examples/([\w-]+)/")


@dataclass(frozen=True)
class Layout:
    """Where the documents are, below *docs*."""

    docs: Path

    @property
    def tutorials(self) -> Path:
        """Return the directory of the tutorials."""
        return self.docs / "tutorials"

    @property
    def configs(self) -> Path:
        """Return the directory that has one of a directory for each config."""
        return self.docs / "config-examples"

    @property
    def pictures(self) -> Path:
        """Return the directory of the pictures, which has nothing else."""
        return self.docs / "images" / "backup-graphs"

    def picture(self, config: str) -> Path:
        """Return where the picture of *config* is."""
        return self.pictures / f"{config}.svg"

    def tutorial_files(self) -> list[Path]:
        """Return every tutorial, without their index."""
        return sorted(
            path for path in self.tutorials.glob("*.md") if path.name != "README.md"
        )

    def has_config(self, config: str) -> bool:
        """Return whether there is an example named *config*."""
        return any((self.configs / config).glob("*.yaml"))


@dataclass(frozen=True)
class Section:
    """A section that shows the graph of *config*; the rest is None until it is made."""

    config: str
    digest: str | None
    video: str | None


def read_sections(text: str) -> list[Section]:
    """Return the sections of a tutorial, in their order."""
    return [
        Section(
            match["config"],
            match["digest"],
            video[1] if (video := _VIDEO.search(match["body"])) else None,
        )
        for match in _SECTION.finditer(text)
    ]


def linked_configs(text: str) -> set[str]:
    """Return the configs that a tutorial links to, which it goes through."""
    return set(_CONFIG_LINK.findall(text))


def replace_section(text: str, config: str, digest: str, video: str) -> str:
    """Return *text* with each section of *config* showing its picture and *video*."""
    section = "\n\n".join(
        (
            f"<!-- BEGIN BACKUP GRAPH: {config} (config: {digest}, by: {_COMMAND}) -->",
            f"![The backup graph of {config}](../images/backup-graphs/{config}.svg)",
            "The same graph during a run:",
            f"<{video}>",
            f"<!-- END BACKUP GRAPH: {config} -->",
        ),
    )
    return _SECTION.sub(
        lambda match: section if match["config"] == config else match[0],
        text,
    )


def compute_digest(config: Path) -> str:
    """
    Return the digest of what the files in *config* say.

    Comments and formatting do not count, since the graph does not show them. The order
    does, as the graph follows it.
    """
    content = {
        path.name: yaml.safe_load(path.read_text(encoding="utf-8"))
        for path in sorted(config.glob("*.yaml"))
    }
    serialized = json.dumps(content, default=str)
    return hashlib.sha256(serialized.encode()).hexdigest()[:16]
