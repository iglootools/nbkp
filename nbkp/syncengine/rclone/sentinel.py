"""The sentinel of a folder on a cloud storage service, which names its syncs."""

from collections.abc import Iterable
from typing import Annotated, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from nbkp.config import SLUG_RULE, SyncSlug


class _Content(BaseModel):
    model_config = ConfigDict(frozen=True)

    version: Literal[2]
    syncs: Annotated[
        tuple[Annotated[SyncSlug, SLUG_RULE], ...],
        Field(min_length=1),
    ]


def render_sentinel(syncs: Iterable[SyncSlug]) -> tuple[str, ...]:
    """Return the lines of the sentinel that gives a folder to *syncs*."""
    return (
        "# Written by nbkp, which copies files here. This folder belongs to the syncs",
        "# below, and no other may write to it. Without this file, the copies stop.",
        "version: 2",
        "syncs:",
        # Quoted, as a slug such as 2024 would be a number.
        *(f'  - "{sync}"' for sync in sorted(syncs)),
    )


def parse_sentinel(text: str) -> tuple[SyncSlug, ...] | None:
    """
    Return the syncs that *text* gives its folder to.

    ``None`` when nbkp does not understand it: somebody changed it, or another version
    of nbkp wrote it.
    """
    try:
        return _Content.model_validate(yaml.safe_load(text)).syncs
    except yaml.YAMLError, ValidationError:
        return None
