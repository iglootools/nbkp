"""What a sentinel holds, on a drive and in a cloud folder: the id of its place."""

from typing import Literal
from uuid import UUID

import yaml
from pydantic import BaseModel, ConfigDict, ValidationError


class Sentinel(BaseModel):
    """What says which place it is in."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    version: Literal[3] = 3
    id: UUID


class _OlderSentinel(BaseModel):
    """What those of cloud folders were: the names of syncs, which say no place."""

    version: Literal[1, 2]


class UnknownSentinelError(ValueError):
    """Somebody changed a sentinel, or another version of nbkp wrote it."""


def id_line(place_id: UUID) -> str:
    """Return the line that says *place_id*, which a generated script looks for."""
    return f'id: "{place_id}"'


def render_sentinel(content: Sentinel) -> str:
    """Return the text of the file for *content*, in ASCII."""
    return "\n".join(
        (
            "# Written by nbkp, which tells this place from any other by its id.",
            "# Without this file, or with another id, the backups that use it stop.",
            f"version: {content.version}",
            id_line(content.id),
        ),
    )


def parse_sentinel(text: str) -> Sentinel | None:
    """
    Return what *text* says, ``None`` when it has no id, as older sentinels.

    Those were empty on a drive, and named syncs in a cloud folder.

    Raises :class:`UnknownSentinelError` when it is anything else.
    """
    if not text.strip():
        return None
    try:
        content = yaml.safe_load(text)
        if _is_older(content):
            return None
        return Sentinel.model_validate(content)
    except (yaml.YAMLError, ValidationError) as e:
        raise UnknownSentinelError(text) from e


def _is_older(content: object) -> bool:
    try:
        _OlderSentinel.model_validate(content)
    except ValidationError:
        return False
    else:
        return True
