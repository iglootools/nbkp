"""
Uploading a video to GitHub, which plays it in the Markdown of any repository.

GitHub only plays what is attached to an issue, a pull request or a comment. Each config
has an issue of its own in :data:`REPOSITORY`, where each video of it is a comment.
"""

import json
import re
import subprocess
from collections.abc import Callable, Sequence
from pathlib import Path
from tempfile import TemporaryDirectory

REPOSITORY = "iglootools/nbkp-media"
"""Holds nothing else, so that nbkp's own issues stay its users'."""

_ATTACHMENT = re.compile(r"https://github\.com/user-attachments/assets/[\w-]+")
_UPLOAD_SECONDS = 300

type GhFn = Callable[[Sequence[str]], str]
"""Runs ``gh`` with arguments and returns what it printed.

Raises ``subprocess.SubprocessError`` or ``OSError`` when it fails."""


class NoAttachmentError(Exception):
    """GitHub took the comment at *url*, but it has no video."""

    def __init__(self, url: str) -> None:
        """Keep *url*, for the user to look at."""
        super().__init__(url)
        self.url = url


def run_gh(arguments: Sequence[str]) -> str:
    """Run ``gh``, which has the user's own credentials."""
    return subprocess.run(
        ["gh", *arguments],
        check=True,
        capture_output=True,
        text=True,
        timeout=_UPLOAD_SECONDS,
    ).stdout


def upload_video(config: str, video: bytes, gh: GhFn = run_gh) -> str:
    """Attach *video* to the issue of *config*, and return the URL that plays it."""
    issue = _find_issue(config, gh) or _create_issue(config, gh)
    with TemporaryDirectory() as directory:
        # The player shows the name of the file.
        path = Path(directory) / f"{config}.mp4"
        path.write_bytes(video)
        comment = gh(
            ["issue", "comment", issue, "-R", REPOSITORY, "--attach", str(path)],
        ).strip()
    comment_id = comment.rpartition("-")[2]
    body = gh(
        ["api", f"repos/{REPOSITORY}/issues/comments/{comment_id}", "--jq", ".body"],
    )
    found = _ATTACHMENT.search(body)
    if found is None:
        raise NoAttachmentError(comment)
    return found[0]


def _find_issue(config: str, gh: GhFn) -> str | None:
    issues = json.loads(
        gh(
            [
                *("issue", "list", "-R", REPOSITORY, "--state", "all"),
                *("--limit", "1000", "--json", "number,title"),
            ],
        ),
    )
    return next(
        (str(issue["number"]) for issue in issues if issue["title"] == config),
        None,
    )


def _create_issue(config: str, gh: GhFn) -> str:
    url = gh(
        [
            *("issue", "create", "-R", REPOSITORY, "--title", config),
            *("--body", f"The videos of the backup graph of `{config}`."),
        ],
    )
    return url.strip().rpartition("/")[2]
