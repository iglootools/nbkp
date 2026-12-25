"""
Give the StrEnum members under the paths given the value `auto()` gives them.

    python tmp-refactoring/enum_auto.py [--keep ENUM]... PATH...

Rewrites a member whose value is its name in lower case, in snake_case or kebab-case.
Reports the others, and leaves the enums named with --keep alone.
"""

import argparse
import ast
import re
import sys
from pathlib import Path


def _members(tree: ast.Module, keep: list[str]) -> list[tuple[str, ast.Constant]]:
    return [
        (target.id, statement.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.ClassDef)
        and node.name not in keep
        and any(ast.unparse(base).endswith("StrEnum") for base in node.bases)
        for statement in node.body
        if isinstance(statement, ast.Assign)
        and isinstance(statement.value, ast.Constant)
        and isinstance(target := statement.targets[0], ast.Name)
    ]


def rewrite(source: str, keep: list[str]) -> tuple[str, list[str]]:
    """Return *source* with its members rewritten, and the members left as they are."""
    members = _members(ast.parse(source), keep)
    matching = [
        value
        for name, value in members
        if str(value.value).replace("-", "_") == name.lower()
    ]
    left = [f"{name} = {value.value!r}" for name, value in members]
    left = [
        text
        for text, (_, value) in zip(left, members, strict=True)
        if value not in matching
    ]
    qualified = re.search(r"^import enum$", source, re.MULTILINE) is not None
    call = "enum.auto()" if qualified else "auto()"
    lines = source.splitlines(keepends=True)
    for value in matching:
        row = value.lineno - 1
        after = re.sub(
            r"^  # noqa: S105.*",
            "",
            lines[row][value.end_col_offset or 0 :],
        )
        lines[row] = lines[row][: value.col_offset] + call + after
    text = "".join(lines)
    if matching and not qualified:
        text = re.sub(
            r"^from enum import (?!.*\bauto\b)(.*)$",
            r"from enum import \1, auto",
            text,
            count=1,
            flags=re.MULTILINE,
        )
    return text, left


def main() -> None:
    """Rewrite the files."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--keep", action="append", default=[])
    parser.add_argument("paths", nargs="+", type=Path)
    given = parser.parse_args()
    for path in sorted(found for root in given.paths for found in root.rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        text, left = rewrite(source, given.keep)
        for member in left:
            sys.stderr.write(f"{path}: left {member}\n")
        if text != source:
            path.write_text(text, encoding="utf-8")


if __name__ == "__main__":
    main()
