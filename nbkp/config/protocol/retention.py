"""The config model of which snapshots to keep."""

from typing import Any

from pydantic import Field

from nbkp.config.protocol.base import ConfigModel, is_raw_mapping
from nbkp.config.protocol.errors import ConfigValidationErrorKind, config_error


class RetentionConfig(ConfigModel):
    """
    Which snapshots to keep.

    The latest one is kept whatever this says.
    """

    last: int = Field(..., ge=1, description="Keep this many of the newest snapshots")


def refuse_max_snapshots(data: Any) -> Any:  # noqa: ANN401 -- unvalidated input
    """
    Refuse the key that ``retention-rules`` replaced, with the limit it had.

    Without this, a config from before would only be told that the key is unknown.
    """
    if is_raw_mapping(data) and "max-snapshots" in data:
        raise config_error(
            ConfigValidationErrorKind.MAX_SNAPSHOTS_REPLACED,
            limit=data["max-snapshots"],
        )
    return data
