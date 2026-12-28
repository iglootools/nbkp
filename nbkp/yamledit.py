"""Editing a YAML file that a person wrote, keeping its comments and its layout."""

import io
import textwrap
from collections.abc import Callable, Mapping, MutableMapping

import yaml
from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError
from ruamel.yaml.util import load_yaml_guess_indent

type EditFn = Callable[[MutableMapping[str, object]], bool]
"""Changes a document in place, and returns whether it did."""


class YamlEditError(Exception):
    """The file cannot be edited."""


def edit_yaml(text: str, edit: EditFn) -> str:
    """
    Return *text* once *edit* changed it, or as it is when that changes nothing.

    The rest keeps its values and comments. Its spacing can change. Raises
    :class:`YamlEditError` when the values would not be the expected ones.
    """
    editor = YAML()
    editor.preserve_quotes = True  # noqa: DC05 -- read by ruamel.yaml
    editor.width = len(text) + 1_000_000  # Wraps no line.
    try:
        document, indent, offset = load_yaml_guess_indent(text, yaml=editor)
        # The parser that reads the file afterwards, to know what it makes of it.
        expected = yaml.safe_load(text)
    except (YAMLError, yaml.YAMLError) as e:
        message = f"it is not valid YAML: {e}"
        raise YamlEditError(message) from e
    if expected is None:
        # Only comments, which the document does not have.
        document, expected, kept = {}, {}, f"{text.rstrip()}\n"
    else:
        kept = ""
    if not isinstance(document, dict) or not isinstance(expected, dict):
        message = "it is not a mapping"
        raise YamlEditError(message)
    if not (edit(document) | edit(expected)):
        return text
    if indent is not None:
        editor.indent(mapping=2, sequence=indent, offset=offset or 0)
    output = io.StringIO()
    editor.dump(document, output)
    result = kept + output.getvalue()
    if yaml.safe_load(result) != expected:
        message = "it cannot be edited without changing the rest of it"
        raise YamlEditError(message)
    return result


def add_entry(text: str, section: str, name: str, value: Mapping[str, object]) -> str:
    """
    Return *text* with *value* as the last entry, *name*, of the mapping *section*.

    Everything else stays as it is, to the character. Raises :class:`YamlEditError`
    when the section is not written as a block, or has that entry.
    """
    try:
        root, before = yaml.compose(text), yaml.safe_load(text) or {}
    except yaml.YAMLError as e:
        message = f"it is not valid YAML: {e}"
        raise YamlEditError(message) from e
    if not isinstance(before, dict):
        message = "it is not a mapping"
        raise YamlEditError(message)
    entries = before.get(section) or {}
    if name in entries:
        message = f"{section} has {name} already"
        raise YamlEditError(message)
    lines = text.splitlines(keepends=True)
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"
    line, column = _end_of(root, section) or (len(lines), None)
    entry = yaml.safe_dump(
        {name: value},
        sort_keys=False,
        allow_unicode=True,
        width=len(text) + 1_000_000,
    )
    added = [
        *(["\n"] if entries or (column is None and lines) else []),
        *([f"{section}:\n"] if column is None else []),
        textwrap.indent(entry, " " * (column or 2)),
    ]
    result = "".join([*lines[:line], *added, *lines[line:]])
    expected = {**before, section: {**entries, name: value}}
    try:
        after = yaml.safe_load(result)
    except yaml.YAMLError:
        after = None
    if after != expected:
        message = f"{section} is not written in a way that can be added to"
        raise YamlEditError(message)
    return result


def _end_of(root: yaml.Node | None, section: str) -> tuple[int, int] | None:
    """Return the line after the last entry of *section*, and the column of them."""
    if not isinstance(root, yaml.MappingNode):
        return None
    found = next((v for k, v in root.value if k.value == section), None)
    if found is None:
        return None
    line, column = int(_last_leaf(found).end_mark.line), int(found.start_mark.column)
    # Without entries yet, it is what follows the colon.
    return (line + 1, column) if _entries_of(found) else (line + 1, 2)


def _entries_of(node: yaml.Node) -> bool:
    return isinstance(node, yaml.MappingNode) and bool(node.value)


def _last_leaf(node: yaml.Node) -> yaml.Node:
    # The mark of a mapping is after the comments that follow it.
    match node:
        case yaml.MappingNode(value=[*_, (_, last)], flow_style=False):
            return _last_leaf(last)
        case yaml.SequenceNode(value=[*_, last], flow_style=False):
            return _last_leaf(last)
        case _:
            return node
