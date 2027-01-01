"""Render what preflight suggests to protect better, as text and JSON."""

from collections.abc import Sequence

from rich.console import RenderableType
from rich.padding import Padding
from rich.syntax import Syntax
from rich.text import Text

from nbkp.config import InPlaceSnapshotEngine, SnapshotEngine
from nbkp.preflight.output.commands import SuggestedCommands
from nbkp.preflight.suggestions import (
    InPlaceSnapshotsSuggestion,
    StrongerEngineSuggestion,
    Suggestion,
)

_SWITCHING_URL = (
    "https://github.com/iglootools/nbkp/blob/main/docs/usage.md"
    "#switch-to-a-stronger-engine"
)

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
    suggestions: Sequence[Suggestion],
    invocation: SuggestedCommands,
) -> list[RenderableType]:
    """
    Return the lines that say what could be protected better, and how.

    None when there is nothing to suggest. *invocation* builds the commands to run.
    """
    return [
        *_in_place_lines(
            [s for s in suggestions if isinstance(s, InPlaceSnapshotsSuggestion)],
            invocation,
        ),
        *_stronger_lines(
            [s for s in suggestions if isinstance(s, StrongerEngineSuggestion)],
        ),
    ]


def _in_place_lines(
    suggestions: Sequence[InPlaceSnapshotsSuggestion],
    invocation: SuggestedCommands,
) -> list[RenderableType]:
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


def _stronger_lines(
    suggestions: Sequence[StrongerEngineSuggestion],
) -> list[RenderableType]:
    if not suggestions:
        return []
    return [
        Text(""),
        Text.assemble(
            ("suggestion: ", "cyan bold"),
            "take these snapshots with a stronger engine, which their filesystem has.",
        ),
        *(line for suggestion in suggestions for line in _stronger_volume(suggestion)),
        Text(""),
        _line(
            "",
            "Do not only change `engine`: the snapshots that are there now may have to"
            " move first. The steps, which keep them:",
        ),
        # A narrow terminal folds it, and it can still be clicked as one link.
        Padding(
            Text(_SWITCHING_URL, style=f"link {_SWITCHING_URL}", overflow="fold"),
            (0, 0, 0, 6),
        ),
        _line(
            "",
            "To keep the engine, and not see this again, set"
            " `suggest-stronger-engine: false` beside it.",
        ),
    ]


def _stronger_volume(suggestion: StrongerEngineSuggestion) -> list[RenderableType]:
    key = "in-place-snapshots" if suggestion.in_place else "snapshots"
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
        _line(
            "",
            f"`engine: {suggestion.stronger}` in `{key}`, instead of"
            f" {suggestion.engine}:",
            4,
        ),
        *(_line("- ", reason, 4) for reason in _stronger_reasons(suggestion)),
    ]


def _stronger_reasons(suggestion: StrongerEngineSuggestion) -> list[str]:
    """Return what the stronger engine brings, then what it asks for."""
    atomic = suggestion.stronger != "reflink"
    return [
        *(
            ["A snapshot is of one moment, guaranteed, however many files there are."]
            if atomic and suggestion.in_place
            else ["A snapshot takes an instant, however many files there are."]
            if atomic and suggestion.engine == "reflink"
            else []
        ),
        *(
            ["Snapshots are read-only, so nothing changes them by mistake."]
            if atomic
            else []
        ),
        *_what_ends(suggestion.engine),
        *(
            [
                "Each folder has to be a subvolume of yours."
                if suggestion.stronger == "btrfs"
                else "Each folder has to be a dataset of its own.",
            ]
            if atomic and suggestion.in_place
            else []
        ),
    ]


def _what_ends(engine: SnapshotEngine) -> list[str]:
    match engine:
        case "hard-link":
            return ["Snapshots no longer share files: editing one leaves the others."]
        case "reflink" | "btrfs" | "zfs":
            return []


def suggestions_json(suggestions: Sequence[Suggestion]) -> list[dict[str, object]]:
    """Return the ``-o json`` entries of *suggestions*."""
    return [_suggestion_json(suggestion) for suggestion in suggestions]


def _suggestion_json(suggestion: Suggestion) -> dict[str, object]:
    match suggestion:
        case InPlaceSnapshotsSuggestion():
            return {
                "kind": "in-place-snapshots",
                "volume": suggestion.volume,
                "filesystem": suggestion.filesystem,
                "engines": list(suggestion.engines),
                "endpoints": list(suggestion.endpoints),
            }
        case StrongerEngineSuggestion():
            return {
                "kind": "stronger-engine",
                "volume": suggestion.volume,
                "filesystem": suggestion.filesystem,
                "engine": suggestion.engine,
                "stronger_engine": suggestion.stronger,
                "in_place": suggestion.in_place,
                "endpoints": list(suggestion.endpoints),
            }


def _volume_lines(
    suggestion: InPlaceSnapshotsSuggestion,
    invocation: SuggestedCommands,
) -> list[RenderableType]:
    init = invocation.command("syncs", "init", "-v", suggestion.volume, "--apply")
    yaml = (
        f"in-place-snapshots: {{engine: {suggestion.engines[0]},"
        " retention-rules: {last: 10}}"
    )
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
