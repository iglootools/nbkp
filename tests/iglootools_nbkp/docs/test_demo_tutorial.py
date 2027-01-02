"""What docs/tutorials/demo.md quotes of the demo, against the demo as it is."""

import re
import shlex
from pathlib import Path

import pytest
import yaml
from iglootools_nbkp.docs.demoexample import build_demo_example
from rich.console import Console
from typer.main import get_command

from nbkp.cli import app
from nbkp.config import Config, LocalVolume, VolumeSlug, passphrase_env_var
from nbkp.demo.graph import DRIVE_MISSING, DRIVE_WRONG
from nbkp.ordering.output import format_rich_tree_graph
from nbkp.remote.testkit.constants import (
    BASTION_CONTAINER_NAME,
    DETACH_DRIVES,
    LUKS_PASSPHRASE,
    NETWORK_NAME,
    PLUG_IN_DRIVE,
    STORAGE_CONTAINER_NAME,
)
from nbkp.sync.testkit.seed import seed_volume

_ROOT = Path(__file__).parents[3]
_EXAMPLE = _ROOT / "docs/config-examples/demo"
_TUTORIAL = (_ROOT / "docs/tutorials/demo.md").read_text(encoding="utf-8")
_README = (_ROOT / "README.md").read_text(encoding="utf-8")
_LAPTOP = (_ROOT / "demo/image/laptop.sh").read_text(encoding="utf-8")
_COMPOSE = yaml.safe_load((_ROOT / "demo/compose.yaml").read_text(encoding="utf-8"))

_BASE_DIR = "/tmp/nbkp-demo"  # noqa: S108 -- as the tutorial names it, never written to
_TREE_WIDTH = 100
"""The width of the terminal that the trees of the tutorial were copied from."""


def _blocks(language: str) -> list[str]:
    pattern = rf"^```{language}\n(.*?)^```$"
    flags = re.DOTALL | re.MULTILINE
    return [found[1] for found in re.finditer(pattern, _TUTORIAL, flags)]


def _commands(program: str) -> list[list[str]]:
    """Return the arguments of each call of *program* in the tutorial."""
    lines = "".join(_blocks("bash")).replace("\\\n", "").splitlines()
    return [
        words[1:]
        for line in lines
        if (words := shlex.split(line, comments=True)) and words[0] == program
    ]


def _the_block_with(text: str) -> str:
    [block] = [block for block in _blocks("text") if text in block]
    return block


@pytest.fixture(scope="module")
def config() -> Config:
    return build_demo_example().with_in_place_snapshots()


@pytest.fixture(scope="module")
def tree(config: Config) -> str:
    """Return what `nbkp ordering graph` prints."""
    console = Console(width=_TREE_WIDTH)
    with console.capture() as capture:
        console.print(format_rich_tree_graph(config))
    return "".join(f"{line.rstrip()}\n" for line in capture.get().splitlines())


def test_the_graph_is_that_of_the_demo(tree: str) -> None:
    assert _the_block_with("database.dump-database") == tree


def test_the_run_has_the_syncs_of_the_demo_and_skips_two_drives(tree: str) -> None:
    run = _the_block_with("✓ step-1")

    assert re.sub("[✓⚠] ", "", run) in tree
    assert re.findall(r"⚠ (\S+)", run) == [
        f"copy-to-{DRIVE_MISSING}",
        f"copy-to-{DRIVE_WRONG}",
    ]


def _nbkp_commands() -> list[list[str]]:
    """Return the calls of nbkp, with a config that exists."""
    return [
        [arg.replace(_BASE_DIR, str(_EXAMPLE)) for arg in args]
        for args in _commands("nbkp")
    ]


@pytest.mark.parametrize("args", _nbkp_commands(), ids=" ".join)
def test_nbkp_has_each_command_and_option(args: list[str]) -> None:
    command, rest = get_command(app), args
    while (commands := getattr(command, "commands", None)) is not None:
        name, *rest = rest
        command = commands[name]
    # Parses, and raises for an option that does not exist, without running it.
    context = command.make_context(command.name, list(rest))

    assert not context.args


def test_the_syncs_and_volumes_it_names_exist(config: Config) -> None:
    text = "\n".join([*_blocks("text"), *_blocks("bash")])
    volumes = re.findall(r"(?:\bvol:|via-bastion:|Volume '| -v )([\w-]+)", text)
    syncs = re.findall(r"--sync ([\w-]+)", text)

    assert volumes
    assert set(volumes) <= {*config.volumes}
    assert syncs
    assert set(syncs) <= {*config.syncs}


def test_the_disk_uuids_are_those_of_the_example() -> None:
    uuids = re.findall(r"UUID: ([0-9a-f-]+)", _TUTORIAL)

    assert uuids
    example = (_EXAMPLE / "disks.yaml").read_text(encoding="utf-8")
    assert all(uuid in example for uuid in uuids)


def test_the_passwords_are_those_the_config_asks_for(config: Config) -> None:
    asked = {passphrase_env_var(id_) for id_ in config.known_credential_ids()}

    assert {args[0] for args in _commands("export")} == {
        f"{name}={LUKS_PASSPHRASE}" for name in asked
    }


def test_the_containers_have_the_names_of_the_demo() -> None:
    docker = [args for args in _commands("docker") if args[0] != "compose"]

    assert ["exec", STORAGE_CONTAINER_NAME, *PLUG_IN_DRIVE, DRIVE_MISSING] in docker
    assert docker[-3:] == [
        ["exec", STORAGE_CONTAINER_NAME, *DETACH_DRIVES],
        ["rm", "-f", STORAGE_CONTAINER_NAME, BASTION_CONTAINER_NAME],
        ["network", "rm", NETWORK_NAME],
    ]


def test_the_files_listed_are_those_seeded(tmp_path: Path) -> None:
    source = LocalVolume(slug=VolumeSlug("src-local-bare"), path=str(tmp_path))
    seed_volume(source, big_file_size_bytes=1)
    seeded = {path.name for path in tmp_path.iterdir()}
    listing = _the_block_with(f"{_BASE_DIR}/src-local-bare:")
    back, sent = (set(part.split()[1:]) for part in listing.split("\n\n"))

    assert sent == seeded
    assert back == seeded - {"excluded"}
    sample = (tmp_path / "sample.txt").read_text(encoding="utf-8")
    assert _the_block_with("a second version").startswith(sample)


@pytest.mark.parametrize("text", [_TUTORIAL, _README], ids=["tutorial", "readme"])
def test_the_compose_commands_start_demos_that_exist(text: str) -> None:
    urls, demos = zip(
        *re.findall(r"^docker compose -f (\S+) run --rm (\S+)$", text, re.MULTILINE),
        strict=True,
    )

    assert set(urls) == {"https://github.com/iglootools/nbkp.git#main:demo"}
    assert set(demos) <= {*_COMPOSE["services"]}


@pytest.mark.parametrize("text", [_TUTORIAL, _LAPTOP], ids=["tutorial", "laptop.sh"])
def test_the_compose_demo_is_removed_by_its_name(text: str) -> None:
    assert set(re.findall(r"docker compose -p (\S+) down", text)) == {_COMPOSE["name"]}


def test_the_image_is_the_one_compose_runs() -> None:
    images = {service["image"] for service in _COMPOSE["services"].values()}

    assert images == {"ghcr.io/iglootools/nbkp-demo:latest"}
    assert "[ghcr.io/iglootools/nbkp-demo]" in _TUTORIAL
    bake = (_ROOT / "docker-bake.hcl").read_text(encoding="utf-8")
    assert re.findall(r'tags\s*= \["(.*)"\]', bake) == [*images]


def test_compose_has_no_variable() -> None:
    """Compose asks to confirm each one when it reads the file from GitHub."""
    text = (_ROOT / "demo/compose.yaml").read_text(encoding="utf-8")

    assert not re.search(r"(?<!\$)\$(?!\$)", text)
