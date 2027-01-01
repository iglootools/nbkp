"""The ``nbkp ordering graph`` command."""

import enum
import sys
from collections.abc import Generator
from contextlib import contextmanager
from io import StringIO
from pathlib import Path
from typing import Annotated, TextIO

import typer
from rich.console import Console

from nbkp.cliwiring.choices import kebab_choice
from nbkp.cliwiring.config import load_config_or_exit
from nbkp.cliwiring.invocation import relative_path
from nbkp.cliwiring.options import CONFIG_OPTION, expand_user_path
from nbkp.cliwiring.output_format import OutputFormat, echo_json
from nbkp.cliwiring.runtime import Runtime, runtime_of
from nbkp.config import Config
from nbkp.ordering.browser import ExportError
from nbkp.ordering.output import (
    VIDEO_NEEDS_FILE,
    build_graph_json,
    format_export_error,
    format_graph_write_failed,
    format_mermaid_ascii_graph,
    format_mermaid_graph,
    format_no_directory,
    format_rich_tree_graph,
    render_html_graph,
)


class GraphOutput(enum.StrEnum):
    """
    What ``nbkp ordering graph`` prints.

    ``human`` and ``json`` as every command; the graph also has drawings
    meant for other programs, so they are output formats too rather than a
    second selector.
    """

    HUMAN = enum.auto()
    JSON = enum.auto()
    MERMAID = enum.auto()
    MERMAID_ASCII = enum.auto()
    HTML = enum.auto()
    SVG = enum.auto()
    MP4 = enum.auto()


def graph_cmd(
    ctx: typer.Context,
    config: CONFIG_OPTION = None,
    output: Annotated[
        GraphOutput,
        typer.Option(
            "--output",
            "-o",
            **kebab_choice(GraphOutput),
            help=(
                "Output format: human (a tree), json, mermaid (Mermaid syntax),"
                " mermaid-ascii (the Mermaid graph drawn as ASCII art), html (a"
                " page to explore the graph, replay a run, and export a picture), svg"
                " (that picture) or mp4 (a video of that replay, which takes --file)."
                " The last two take Chrome, or a browser like it"
            ),
        ),
    ] = GraphOutput.HUMAN,
    file: Annotated[
        Path | None,
        typer.Option(
            "--file",
            "-f",
            help="Write the output to this file instead of stdout",
            file_okay=True,
            dir_okay=False,
            callback=expand_user_path,
        ),
    ] = None,
) -> None:
    """Display the backup graph."""
    if output is GraphOutput.MP4 and file is None:
        typer.echo(VIDEO_NEEDS_FILE, err=True)
        raise typer.Exit(2)
    # Said now, and not after a recording.
    if file is not None and not file.parent.is_dir():
        typer.echo(format_no_directory(relative_path(file)), err=True)
        raise typer.Exit(2)

    runtime = runtime_of(ctx)
    cfg = load_config_or_exit(
        runtime,
        config,
        OutputFormat.JSON if output is GraphOutput.JSON else OutputFormat.HUMAN,
    )
    if file is None:
        _print_graph(runtime, cfg, output, sys.stdout)
    else:
        _write(file, _file_content(runtime, cfg, output))


def _print_graph(
    runtime: Runtime,
    cfg: Config,
    output: GraphOutput,
    stream: TextIO,
) -> None:
    match output:
        case GraphOutput.JSON:
            echo_json(build_graph_json(cfg), stream)
        case GraphOutput.HUMAN:
            Console(file=stream).print(format_rich_tree_graph(cfg))
        case GraphOutput.MERMAID_ASCII:
            Console(file=stream).print(format_mermaid_ascii_graph(cfg))
        case GraphOutput.MERMAID:
            # soft_wrap: lines wider than the terminal stay whole,
            # since the output is piped into a mermaid renderer.
            Console(file=stream).print(format_mermaid_graph(cfg), soft_wrap=True)
        case GraphOutput.HTML:
            typer.echo(render_html_graph(cfg), nl=False, file=stream)
        case GraphOutput.SVG:
            typer.echo(_draw(runtime, render_html_graph(cfg)), file=stream)
        case GraphOutput.MP4:
            message = "a video is no text"
            raise ValueError(message)


def _file_content(runtime: Runtime, cfg: Config, output: GraphOutput) -> bytes:
    match output:
        case GraphOutput.MP4:
            return _record(runtime, render_html_graph(cfg))
        case _:
            text = StringIO()
            _print_graph(runtime, cfg, output, text)
            return text.getvalue().encode()


def _draw(runtime: Runtime, page: str) -> str:
    with _export_or_exit():
        return runtime.draw_graph(page, runtime.which)


def _record(runtime: Runtime, page: str) -> bytes:
    typer.echo("Recording a run, which takes as long as the video...", err=True)
    with _export_or_exit():
        return runtime.record_run(page, runtime.which)


@contextmanager
def _export_or_exit() -> Generator[None]:
    try:
        yield
    except ExportError as e:
        Console(stderr=True).print(format_export_error(e))
        raise typer.Exit(1) from e


def _write(file: Path, content: bytes) -> None:
    try:
        file.write_bytes(content)
    except OSError as e:
        typer.echo(format_graph_write_failed(relative_path(file), e), err=True)
        raise typer.Exit(1) from e
    typer.echo(f"Wrote {relative_path(file)}", err=True)
