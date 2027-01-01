"""The choice of the engine for a forge."""

from nbkp.config import GithubService
from nbkp.syncengine.forge.engine import ForgeEngine
from nbkp.syncengine.forge.github.engine import GithubEngine


def engine_of(service: GithubService) -> ForgeEngine:
    """Return the engine that reads from *service*."""
    match service:
        case GithubService():
            return GithubEngine()
