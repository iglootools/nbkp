"""Render what preflight suggests to protect better, as text and JSON."""

from collections.abc import Sequence

from rich.console import RenderableType
from rich.padding import Padding
from rich.syntax import Syntax
from rich.text import Text

from nbkp.config import InPlaceSnapshotEngine
from nbkp.preflight.output.commands import SuggestedCommands
from nbkp.preflight.suggestions import InPlaceSnapshotsSuggestion

_WHY = (
    "A backup then copies a snapshot, rather than files that change while it runs.",
    "A file changed or deleted by mistake can be taken back from the same drive.",
)

_ENGINES: dict[InPlaceSnapshotEngine, str] = {
    "btrfs": (
        "engine btrfs: the snapshot is of one moment, guaranteed. Each folder has to be"
        " a subvolume of yours"
    ),
    "zfs": (
        "engine zfs: the snapshot is of one moment, guaranteed. Each folder has to be a"
        " dataset of its own"
    ),
    "reflink": (
        "engine reflink: works for any folder that you can read whole, also what"
        " `filters` leave out. It clones file after file, so what changes in those"
        " seconds or minutes can still be half in it"
    ),
}


def format_suggestions(
    suggestions: Sequence[InPlaceSnapshotsSuggestion],
    invocation: SuggestedCommands,
) -> list[RenderableType]:
    """
    Return the lines that say what could be protected better, and how.

    None when there is nothing to suggest. *invocation* builds the commands to run.
    """
    if not suggestions:
        return []
    return [
        Text(""),
        Text.assemble(
            ("suggestion: ", "cyan bold"),
            "keep snapshots of these folders, on the drive they are on.",
        ),
        *(_line("- ", reason) for reason in _WHY),
        _line(
            "- ",
            "They take little space, but they are on the drive of the folder: they do"
            " not replace a backup.",
        ),
        *(
            line
            for suggestion in suggestions
            for line in _volume_lines(suggestion, invocation)
        ),
        _line(
            "",
            "To do without, and not see this again, set `in-place-snapshots: false` on"
            " the sync endpoint.",
        ),
    ]


def suggestions_json(
    suggestions: Sequence[InPlaceSnapshotsSuggestion],
) -> list[dict[str, object]]:
    """Return the ``-o json`` entries of *suggestions*."""
    return [
        {
            "kind": "in-place-snapshots",
            "volume": suggestion.volume,
            "filesystem": suggestion.filesystem,
            "engines": list(suggestion.engines),
            "endpoints": list(suggestion.endpoints),
        }
        for suggestion in suggestions
    ]


def _volume_lines(
    suggestion: InPlaceSnapshotsSuggestion,
    invocation: SuggestedCommands,
) -> list[RenderableType]:
    init = invocation.command("syncs", "init", "-v", suggestion.volume, "--apply")
    yaml = f"in-place-snapshots: {{engine: {suggestion.engines[0]}, max-snapshots: 10}}"
    return [
        Text(""),
        Padding(
            Text.assemble(
                "Volume ",
                (suggestion.volume, "bold"),
                f" ({suggestion.filesystem}): {', '.join(suggestion.endpoints)}",
            ),
            (0, 0, 0, 2),
        ),
        *(_line("- ", _ENGINES[engine], 4) for engine in suggestion.engines),
        _line("", "Add this to the volume in the config, then run the command:", 4),
        _code(yaml, "yaml"),
        _code(init, "bash"),
    ]


def _line(bullet: str, text: str, indent: int = 2) -> Padding:
    return Padding(Text(f"{bullet}{text}"), (0, 0, 0, indent))


def _code(code: str, language: str) -> Padding:
    # Without word_wrap, rich drops what does not fit in the width of the terminal.
    syntax = Syntax(
        code,
        language,
        theme="monokai",
        background_color="default",
        word_wrap=True,
    )
    return Padding(syntax, (0, 0, 0, 6))
