"""What the sentinels of volumes and sync endpoints hold: the id of their place."""

from typing import Literal
from uuid import UUID

import yaml
from pydantic import BaseModel, ConfigDict, ValidationError


class Sentinel(BaseModel):
    """What says which place it is in."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    version: Literal[3] = 3
    id: UUID


class UnknownSentinelError(ValueError):
    """Somebody changed a sentinel, or another version of nbkp wrote it."""


def render_sentinel(content: Sentinel) -> str:
    """Return the text of the file for *content*, in ASCII."""
    return "\n".join(
        (
            "# Written by nbkp, which tells this place from any other by its id.",
            "# Without this file, or with another id, the backups that use it stop.",
            f"version: {content.version}",
            f'id: "{content.id}"',
        ),
    )


def parse_sentinel(text: str) -> Sentinel | None:
    """
    Return what *text* says, ``None`` when it is empty, as older sentinels are.

    Raises :class:`UnknownSentinelError` when it is anything else.
    """
    if not text.strip():
        return None
    try:
        return Sentinel.model_validate(yaml.safe_load(text))
    except (yaml.YAMLError, ValidationError) as e:
        raise UnknownSentinelError(text) from e
