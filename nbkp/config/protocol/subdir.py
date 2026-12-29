"""A directory below another one, as the config names it."""

from typing import Annotated

from pydantic import BeforeValidator

from nbkp.config.protocol.errors import ConfigValidationErrorKind, config_error


def _normalize(value: object) -> object:
    """
    Return the subdir in canonical form, or ``None`` if nothing is left.

    Empty and ``.`` segments are dropped, so that equivalent spellings compare equal in
    the duplicate and nested location checks. A ``..`` segment is an ``invalid-subdir``
    error: it could point outside the volume and its sentinel.
    """
    # Non-strings pass through so pydantic rejects them (e.g. an unquoted
    # ``subdir: 2024``) instead of silently targeting the root.
    match value:
        case str():
            segments = [s for s in value.split("/") if s not in {"", "."}]
            if ".." in segments:
                raise config_error(
                    ConfigValidationErrorKind.INVALID_SUBDIR,
                    subdir=value,
                )
            else:
                return "/".join(segments) or None
        case _:
            return value


Directory = Annotated[str, BeforeValidator(_normalize)]
"""As :data:`Subdir`, for a path that must name a directory below where it starts."""

Subdir = Annotated[str | None, BeforeValidator(_normalize)]
"""A path that stays below where it starts, None being that directory itself."""
