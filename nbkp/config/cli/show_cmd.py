"""The ``nbkp config show`` command."""

import typer
from rich.console import Console

from nbkp.cliwiring.config import load_config_files_or_exit, resolve_endpoints
from nbkp.cliwiring.options import CONFIG_OPTION, OUTPUT_OPTION
from nbkp.cliwiring.output_format import OutputFormat, echo_json
from nbkp.cliwiring.runtime import runtime_of
from nbkp.config import SyncsFile
from nbkp.config.output import (
    config_file_json,
    endpoints_by_location,
    format_human_config,
)


def show_cmd(
    ctx: typer.Context,
    config: CONFIG_OPTION = None,
    output: OUTPUT_OPTION = OutputFormat.HUMAN,
) -> None:
    """
    Load, validate, and render the config and its files as tables or JSON.

    Useful for verifying that inheritance, filters, and cross-references resolve
    correctly.
    """
    runtime = runtime_of(ctx)
    loaded = load_config_files_or_exit(
        runtime,
        config,
        output,
        syncs=SyncsFile.OPTIONAL,
    )
    cfg = loaded.config
    match output:
        case OutputFormat.JSON:
            echo_json(
                {
                    "files": [config_file_json(file) for file in loaded.files],
                    "locations": endpoints_by_location(cfg),
                    **cfg.model_dump(by_alias=True, mode="json"),
                },
            )
        case OutputFormat.HUMAN:
            resolved = resolve_endpoints(
                cfg,
                None,
                None,
                None,
                ssh_config_path=runtime.ssh_config_path(),
            )
            Console().print(
                format_human_config(
                    cfg,
                    resolved_endpoints=resolved,
                    files=loaded.files,
                ),
            )
