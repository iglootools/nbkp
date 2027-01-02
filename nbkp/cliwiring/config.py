"""Config loading and endpoint resolution shared by every command."""

from collections.abc import Collection, Sequence
from pathlib import Path

from nbkp.cliwiring.errors import UnknownNamesError, exit_on_error
from nbkp.cliwiring.output_format import OutputFormat
from nbkp.cliwiring.runtime import Runtime
from nbkp.config import (
    Config,
    ConfigError,
    ConfigErrorKind,
    LoadedConfig,
    ServiceSlug,
    SshEndpoint,
    SshEndpointSlug,
    SyncsFile,
    SyncSlug,
    VolumeSlug,
)
from nbkp.remote.endpoints import EndpointFilter, NetworkType, ResolvedEndpoints
from nbkp.remote.output import format_ssh_config_problem
from nbkp.remote.resolution import (
    SshConfigError,
    dialed_endpoints,
    resolve_all_endpoints,
)


def load_config_or_exit(
    runtime: Runtime,
    config_dir: str | Path | None,
    output_format: OutputFormat = OutputFormat.HUMAN,
    *,
    syncs: SyncsFile = SyncsFile.REQUIRED,
) -> Config:
    """Load the config, or exit, as :func:`load_config_files_or_exit` does."""
    return load_config_files_or_exit(
        runtime,
        config_dir,
        output_format,
        syncs=syncs,
    ).config


def load_config_files_or_exit(
    runtime: Runtime,
    config_dir: str | Path | None,
    output_format: OutputFormat = OutputFormat.HUMAN,
    *,
    syncs: SyncsFile = SyncsFile.REQUIRED,
) -> LoadedConfig:
    """
    Load the config and the files it is from, or exit with code 2 on error.

    When no directory is given, the config is searched for in *runtime*'s environment.
    A command that is about the drives alone gives ``SyncsFile.IGNORED``.

    The error is rendered in the command's output format: a Rich panel on
    stderr, or a JSON ``{"error": ...}`` object on stdout for ``-o json`` so
    scripted callers can still parse the output.
    """
    try:
        return runtime.load_config_files(config_dir, syncs)
    except ConfigError as e:
        exit_on_error(e, output_format)


def require_known(
    kind: str,
    unknown: Sequence[str],
    known: Collection[str],
    output_format: OutputFormat,
) -> None:
    """
    Exit 2 when an option names a *kind* of thing the config does not define.

    The kind is ``sync``, ``volume``, ``location``, ``service`` or ``credential``.

    Without this, a typo (in a timer entry, say) filters everything out and
    the command reports success having done nothing. The error is rendered in
    the command's output format by :func:`~.errors.exit_on_error`.
    """
    if unknown:
        exit_on_error(UnknownNamesError(kind, unknown, known), output_format)


def require_known_syncs(
    cfg: Config,
    names: list[str] | None,
    output_format: OutputFormat,
) -> list[SyncSlug] | None:
    """Return the syncs ``--sync`` names, or exit 2 when one is unknown."""
    return _require_slugs("sync", names, cfg.syncs, output_format)


def require_known_volumes(
    cfg: Config,
    names: list[str] | None,
    output_format: OutputFormat,
) -> list[VolumeSlug] | None:
    """Return the volumes ``--volume`` names, or exit 2 when one is unknown."""
    return _require_slugs("volume", names, cfg.volumes, output_format)


def require_known_services(
    cfg: Config,
    names: list[str] | None,
    output_format: OutputFormat,
) -> list[ServiceSlug] | None:
    """Return the services ``--service`` names, or exit 2 when one is unknown."""
    return _require_slugs("service", names, cfg.services, output_format)


def _require_slugs[S: str](
    kind: str,
    names: list[str] | None,
    known: Collection[S],
    output_format: OutputFormat,
) -> list[S] | None:
    """
    Return *names* as slugs, or exit 2 when one of them is not in *known*.

    ``None``, for an option that was not given, stays ``None``.
    """
    unknown = [name for name in names or [] if name not in known]
    require_known(kind, unknown, known, output_format)
    return (
        [slug for name in names for slug in known if slug == name]
        if names is not None
        else None
    )


def build_endpoint_filter(
    locations: list[str] | None,
    exclude_locations: list[str] | None,
    network: NetworkType | None,
) -> EndpointFilter | None:
    """``None`` when no option narrows the endpoint selection."""
    locs = locations or []
    excl = exclude_locations or []
    return (
        EndpointFilter(locations=locs, exclude_locations=excl, network=network)
        if locs or excl or network is not None
        else None
    )


def _require_known_locations(
    cfg: Config,
    locations: list[str] | None,
    exclude_locations: list[str] | None,
    output_format: OutputFormat,
) -> None:
    """
    Exit 2 when a location option names a location the config does not define.

    The option is ``--location`` or ``--exclude-location``.
    """
    known = cfg.known_locations()
    requested: list[str] = [*(locations or []), *(exclude_locations or [])]
    values = list(dict.fromkeys(requested))
    unknown = [value for value in values if value not in known]
    require_known("location", unknown, known, output_format)


def resolve_endpoints(
    cfg: Config,
    locations: list[str] | None,
    exclude_locations: list[str] | None,
    network: NetworkType | None,
    output_format: OutputFormat = OutputFormat.HUMAN,
    *,
    ssh_config_path: Path,
) -> ResolvedEndpoints:
    """
    Resolve the endpoints, or exit 2 on an SSH config value nbkp cannot use.

    *ssh_config_path* is the OpenSSH client config to read (the runtime's
    :meth:`~.runtime.Runtime.ssh_config_path`). Exit with code 2, like a config
    error, naming that file, when it gives a host a value nbkp cannot use.
    """
    _require_known_locations(cfg, locations, exclude_locations, output_format)
    ef = build_endpoint_filter(locations, exclude_locations, network)
    try:
        return resolve_all_endpoints(cfg, ef, ssh_config_path=ssh_config_path)
    except SshConfigError as e:
        exit_on_error(_ssh_config_error(e, ssh_config_path), output_format)


def dialed_endpoints_or_exit(
    cfg: Config,
    output_format: OutputFormat,
    *,
    ssh_config_path: Path,
) -> dict[SshEndpointSlug, SshEndpoint]:
    """Return every endpoint as ``ssh`` connects to it, or exit 2 as above."""
    try:
        return dialed_endpoints(cfg, ssh_config_path=ssh_config_path)
    except SshConfigError as e:
        exit_on_error(_ssh_config_error(e, ssh_config_path), output_format)


def _ssh_config_error(e: SshConfigError, path: Path) -> ConfigError:
    detail = format_ssh_config_problem(e)
    return ConfigError(ConfigErrorKind.INVALID_SSH_CONFIG, path=path, detail=detail)
