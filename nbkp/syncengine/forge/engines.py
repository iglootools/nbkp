"""The choice of the engine for a forge."""

from nbkp.config import ForgeKind
from nbkp.syncengine.forge.engine import ForgeEngine
from nbkp.syncengine.forge.forgejo.engine import ForgejoEngine
from nbkp.syncengine.forge.github.engine import GithubEngine
from nbkp.syncengine.forge.gitlab.engine import GitlabEngine


def engine_of(kind: ForgeKind) -> ForgeEngine:
    """Return the engine that reads from a forge of *kind*."""
    match kind:
        case "github":
            return GithubEngine()
        case "gitlab":
            return GitlabEngine()
        case "forgejo":
            return ForgejoEngine()
