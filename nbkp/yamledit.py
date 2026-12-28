"""Editing a YAML file that a person wrote, keeping its comments and its layout."""

import io
from collections.abc import Callable, MutableMapping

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
