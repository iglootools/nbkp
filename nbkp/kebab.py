"""
How an enum member is written outside the code: in kebab-case.

A member's value is its name in lower case, as ``auto()`` gives it. What a user types
or reads, and what a script parses, is kebab-case.
"""

from enum import StrEnum


def kebab(member: StrEnum) -> str:
    """Return *member*'s value in kebab-case."""
    return member.value.replace("_", "-")
