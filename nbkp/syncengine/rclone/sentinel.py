"""The sentinel of a folder on a cloud storage service, which names its sync."""

from typing import Annotated, Literal

import yaml
from pydantic import BaseModel, ConfigDict, ValidationError

from nbkp.config import SLUG_RULE, SyncSlug


class _Content(BaseModel):
    model_config = ConfigDict(frozen=True)

    version: Literal[1]
    sync: Annotated[SyncSlug, SLUG_RULE]


def render_sentinel(sync: SyncSlug) -> tuple[str, ...]:
    """Return the lines of the sentinel that gives a folder to *sync*."""
    return (
        "# Written by nbkp, which copies files here. This folder belongs to the sync",
        "# below, and no other may write to it. Without this file, the copies stop.",
        "version: 1",
        # Quoted, as a slug such as 2024 would be a number.
        f'sync: "{sync}"',
    )


def parse_sentinel(text: str) -> SyncSlug | None:
    """
    Return the sync that *text* gives its folder to.

    ``None`` when nbkp does not understand it: somebody changed it, or a newer nbkp
    wrote it.
    """
    try:
        return _Content.model_validate(yaml.safe_load(text)).sync
    except yaml.YAMLError, ValidationError:
        return None
