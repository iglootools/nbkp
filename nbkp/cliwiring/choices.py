"""Option values taken from an enum, which the user types in kebab-case."""

from collections.abc import Callable
from enum import StrEnum
from typing import TypedDict

from nbkp.kebab import kebab


class KebabChoice[E: StrEnum](TypedDict):
    """The ``typer.Option`` parameters that offer an enum's members in kebab-case."""

    parser: Callable[[str], E]  # noqa: DC06 -- unpacked into typer.Option
    metavar: str  # noqa: DC06 -- unpacked into typer.Option
    autocompletion: Callable[[str], list[str]]  # noqa: DC06 -- unpacked into typer.Option


class UnknownChoiceError(ValueError):
    """A value is none of an option's choices; Typer reports it as a usage error."""

    def __init__(self, value: str, choices: list[str]) -> None:
        """Build the error from the value typed and the choices offered."""
        self.value = value
        self.choices = choices
        super().__init__(
            f"{value!r} is not one of {', '.join(map(repr, choices))}.",
        )


def kebab_choice[E: StrEnum](enum_cls: type[E]) -> KebabChoice[E]:
    """
    Return the parameters for an option whose values are *enum_cls*'s members.

    Typer offers an enum's values as they are, so an enum with a value of several
    words would be typed in snake_case. An option whose default is such a value also
    needs ``show_default=False``, since Typer shows the default's value too.
    """
    members = {kebab(member): member for member in enum_cls}

    def parse(value: str) -> E:
        # Typer also passes the default, which is a member already.
        if isinstance(value, enum_cls):
            return value
        elif value in members:
            return members[value]
        else:
            raise UnknownChoiceError(value, list(members))

    def complete(incomplete: str) -> list[str]:
        return [name for name in members if name.startswith(incomplete)]

    return KebabChoice(
        parser=parse,
        metavar=f"<{'|'.join(members)}>",
        autocompletion=complete,
    )
