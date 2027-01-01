"""Move docs/tutorial*.md to docs/tutorials/, and correct the paths to and from them."""

import os
import re
import subprocess
from pathlib import Path, PurePosixPath

NAMES = {
    "tutorial.md": "raspberry-pi-hub.md",
    "tutorial-mega.md": "mega.md",
    "tutorial-restic-b2.md": "restic-b2.md",
    "tutorial-restic-mega.md": "restic-mega.md",
    "tutorial-rclone-crypt-kdrive.md": "rclone-crypt-kdrive.md",
    "tutorial-rclone-crypt-mega.md": "rclone-crypt-mega.md",
}
MOVES = {f"docs/{old}": f"docs/tutorials/{new}" for old, new in NAMES.items()}
LINK = re.compile(r"(\]\()([^)#\s:]+)((?:#[^)\s]*)?\))")
# From the root, in a URL of the repository, a comment or a link's text.
FROM_ROOT = re.compile(r"docs/(tutorial(?:-[a-z0-9-]+)?\.md)")


def _relink(text: str, old: str, new: str) -> str:
    def replace(match: re.Match[str]) -> str:
        target = os.path.normpath(PurePosixPath(old).parent / match[2])
        moved = MOVES.get(target, target)
        if old == new and moved == target:
            return match[0]
        slash = "/" if match[2].endswith("/") else ""
        path = os.path.relpath(moved, PurePosixPath(new).parent)
        return f"{match[1]}{path}{slash}{match[3]}"

    return LINK.sub(replace, text)


def main() -> None:
    """Move the tutorials, then rewrite each tracked file that points at one."""
    files = subprocess.run(
        ["git", "ls-files"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.splitlines()
    Path("docs/tutorials").mkdir(exist_ok=True)
    for old in files:
        if not old.endswith((".md", ".yaml")):
            continue
        new = MOVES.get(old, old)
        text = Path(old).read_text(encoding="utf-8")
        linked = _relink(text, old, new) if old.endswith(".md") else text
        wanted = FROM_ROOT.sub(lambda m: MOVES[f"docs/{m[1]}"], linked)
        if new != old:
            subprocess.run(["git", "mv", old, new], check=True)
        if wanted != text:
            Path(new).write_text(wanted, encoding="utf-8")


if __name__ == "__main__":
    main()
