"""Shell completion of the names that the config defines."""

from collections.abc import Callable, Iterable

import typer

from nbkp.cliwiring.runtime import Runtime, runtime_of
from nbkp.config import Config, ConfigError, SyncsFile

type NamesFn = Callable[[Config, Runtime], Iterable[str]]
"""Returns the names that an option takes, out of the config."""

type CompleteFn = Callable[[typer.Context, str], list[str]]
"""What ``typer.Option`` takes as ``autocompletion``."""


def complete_names(
    names: NamesFn,
    *,
    syncs: SyncsFile = SyncsFile.IGNORED,
) -> CompleteFn:
    """
    Return the completion of an option whose values are *names* of the config.

    It reads the config that ``--config`` names on the line being typed, or the one the
    command would find. *syncs* is for names that ``syncs.yaml`` defines: the others
    complete even when that file is invalid.

    It offers nothing when the config cannot be loaded. An error would be printed in the
    middle of the line being typed, and running the command reports it.
    """

    def complete(ctx: typer.Context, incomplete: str) -> list[str]:
        runtime = runtime_of(ctx)
        try:
            config = runtime.load_config_files(ctx.params.get("config"), syncs).config
        except ConfigError:
            return []
        return [name for name in names(config, runtime) if name.startswith(incomplete)]

    return complete
