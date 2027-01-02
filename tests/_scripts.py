"""The scripts of ``nbkp sh``, for drives that the seed marked."""

from datetime import datetime

from nbkp.config import Config
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.sh import ScriptOptions, generate_script
from nbkp.sync.testkit.seed import seed_lock


def script_of(
    config: Config,
    options: ScriptOptions,
    *,
    now: datetime,
    resolved_endpoints: ResolvedEndpoints,
) -> str:
    """Return the script of *config*, whose places all have the ids of the seed."""
    return generate_script(
        config,
        options,
        now=now,
        resolved_endpoints=resolved_endpoints,
        lock=seed_lock(config),
    )
