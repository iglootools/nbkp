"""The ``--output`` formats, and printing a command's result as JSON."""

import json
import sys
from collections.abc import Mapping
from enum import StrEnum, auto
from typing import TextIO

from pydantic import BaseModel
from pydantic_core import PydanticSerializationError, to_jsonable_python

from nbkp.kebab import kebab


class OutputFormat(StrEnum):
    """How a command prints its result: Rich tables for a human, or JSON."""

    HUMAN = auto()
    JSON = auto()


class NotJsonSerializableError(TypeError):
    """
    A value has no JSON form.

    A ``TypeError``, as :mod:`json` expects from a ``default`` encoder.
    """

    def __init__(self, value: object) -> None:
        """Build the error from the value; it keeps only the value's type name."""
        self.type_name = type(value).__name__
        super().__init__(f"Object of type {self.type_name} is not JSON serializable")


def _as_json_value(value: object) -> object:
    """
    Return *value* as JSON-native data, its enum members in kebab-case.

    Models are dumped as Python values, so their enum members are still members here
    and can be told from text; pydantic then gives a ``datetime``, and every other
    leaf without a JSON counterpart, the form ``mode="json"`` would.
    """
    match value:
        case StrEnum():
            return kebab(value)
        case BaseModel():
            return _as_json_value(value.model_dump())
        case Mapping():
            return {str(_as_json_value(k)): _as_json_value(v) for k, v in value.items()}
        case list() | tuple() | set() | frozenset():
            return [_as_json_value(item) for item in value]
        case _:
            try:
                return to_jsonable_python(value)
            except PydanticSerializationError as error:
                raise NotJsonSerializableError(value) from error


def echo_json(data: object, stream: TextIO | None = None) -> None:
    """
    Print *data* as indented JSON, serializing any Pydantic models within.

    It goes to standard output, or to *stream*.

    Commands pass their models and enum members through as they are instead of
    dumping them at the call site, so what each becomes in JSON is decided in exactly
    one place. Dumping per call site is what let ``datetime`` fields through
    unserialized: the failure only surfaces once an optional field like a
    ``latest`` symlink's snapshot is actually populated, so a fixture that
    leaves it unset reports success either way.
    """
    (stream or sys.stdout).write(json.dumps(_as_json_value(data), indent=2) + "\n")
