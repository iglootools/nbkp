"""The ``credentials keyring-status`` command."""

import typer
from rich.console import Console

from nbkp.cliwiring.config import load_config_or_exit
from nbkp.cliwiring.options import CONFIG_OPTION, OUTPUT_OPTION
from nbkp.cliwiring.output_format import OutputFormat, echo_json
from nbkp.cliwiring.runtime import runtime_of
from nbkp.config import Config, SyncsFile
from nbkp.credentials import (
    CredentialPrefetch,
    apply_fallback,
    collect_credential_uses,
    is_prefetchable,
    prefetch_credentials,
    retrieve_credential,
)
from nbkp.credentials.output import build_keyring_status_table, keyring_status_json


def keyring_status_cmd(
    ctx: typer.Context,
    config: CONFIG_OPTION = None,
    output: OUTPUT_OPTION = OutputFormat.HUMAN,
) -> None:
    """
    Check whether the secrets nbkp needs are available in the credential store.

    They are the passphrases of volumes and the credentials of syncs. A GitHub
    token may be the one that `gh` uses instead. Exits 1 when one the provider was
    asked for is missing, so a setup script can check the store before scheduling a
    run.
    """
    runtime = runtime_of(ctx)
    cfg = load_config_or_exit(runtime, config, output, syncs=SyncsFile.OPTIONAL)
    # Same sweep as the one run/mount perform before touching any device, so
    # this command triggers exactly the approval prompts a run would — and,
    # like it, never prompts interactively for the ``prompt`` provider.
    prefetched = prefetch_credentials(
        cfg,
        lambda pid: retrieve_credential(
            pid,
            cfg.credential_provider,
            cfg.credential_command,
            runtime.environ,
            run=runtime.run_credential_command,
        ),
    )
    fallbacks = cfg.secret_fallbacks()
    results = [
        apply_fallback(
            result,
            fallbacks.get(result.credential_id),
            runtime.environ,
            runtime.run_credential_command,
        )
        for result in prefetched
    ]
    match output:
        case OutputFormat.JSON:
            echo_json(keyring_status_json(cfg, results))
        case OutputFormat.HUMAN:
            _print_human_status(cfg, results)
    if any(not result.success for result in results):
        raise typer.Exit(1)


def _print_human_status(cfg: Config, results: list[CredentialPrefetch]) -> None:
    if not collect_credential_uses(cfg):
        typer.echo("No volume or sync needs a credential.", err=True)
    elif not is_prefetchable(cfg.credential_provider):
        typer.echo(
            f"Credential provider '{cfg.credential_provider.value}' asks for each"
            " secret interactively, when it is needed; there is nothing to check"
            " ahead of a run.",
            err=True,
        )
    else:
        Console().print(build_keyring_status_table(cfg, results))
