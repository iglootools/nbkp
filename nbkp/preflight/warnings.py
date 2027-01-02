"""
What preflight warns of: a risk that the config takes, and that no fix removes.

A warning never keeps a sync from running, nor changes the exit status of a command,
whatever the strictness. Unlike a suggestion, it says so at each run too.
"""

from collections.abc import Collection
from dataclasses import dataclass

from nbkp.config import Config, SyncSlug
from nbkp.syncengine.engines import beta_since


@dataclass(frozen=True)
class BetaEngineWarning:
    """Syncs whose tool is a beta, which may lose what it stored."""

    engine: str
    minimum_version: str
    syncs: tuple[SyncSlug, ...]


def find_warnings(
    config: Config,
    checked: Collection[SyncSlug],
) -> list[BetaEngineWarning]:
    """Return what to warn of, for those of the *checked* syncs that are enabled."""
    betas = [
        (sync.type, version, slug)
        for slug, sync in config.syncs.items()
        if slug in checked
        and sync.enabled
        and (version := beta_since(sync)) is not None
    ]
    return [
        BetaEngineWarning(
            engine=engine,
            minimum_version=version,
            syncs=tuple(slug for e, v, slug in betas if (e, v) == (engine, version)),
        )
        for engine, version in dict.fromkeys((e, v) for e, v, _ in betas)
    ]
