"""
The Compose demo is the demo of `nbkp demo seed`, and what the two share stays the same.

Python builds the image of the storage host and starts its containers with the Docker
SDK, as the package has to work without the repository. docker-bake.hcl and
demo/compose.yaml do the same for the published image.
"""

import re
from collections.abc import Generator
from pathlib import Path
from unittest.mock import MagicMock, patch  # noqa: TID251 -- (a) the Docker SDK client

import pytest
import yaml
from docker.models.containers import ExecResult

from nbkp.remote.testkit.constants import DOCKER_DIR
from nbkp.remote.testkit.docker import (
    build_docker_image,
    start_storage_container,
    start_unprivileged_storage_container,
)

_ROOT = Path(__file__).parents[2]
_BAKE = (_ROOT / "docker-bake.hcl").read_text(encoding="utf-8")
_SERVICES = yaml.safe_load(
    (_ROOT / "demo/compose.yaml").read_text(encoding="utf-8"),
)["services"]
_KEY = "ssh-ed25519 AAAA nbkp-demo"


@pytest.fixture(autouse=True)
def docker_client() -> Generator[MagicMock]:
    client = MagicMock()
    container = client.containers.run.return_value
    container.ports = {"22/tcp": [{"HostPort": "32768"}]}
    container.exec_run.return_value = ExecResult(0, b"")
    with patch(
        "nbkp.remote.testkit.docker.dockerlib.from_env",
        return_value=client,
    ):
        yield client


def _bake_target(name: str) -> dict[str, str]:
    """Return the attributes of a target, as written."""
    [body] = re.findall(
        rf'^target "{name}" {{\n(.*?)^}}',
        _BAKE,
        re.DOTALL | re.MULTILINE,
    )
    return dict(re.findall(r"^  ([\w-]+)\s*= (.+)$", body, re.MULTILINE))


def test_bake_and_python_build_the_same_storage_host(docker_client: MagicMock) -> None:
    build_docker_image()

    built = docker_client.images.build.call_args.kwargs
    assert _bake_target("storage-host") == {
        "context": f'"{Path(built["path"]).relative_to(_ROOT)}"',
    }
    # Anything more, such as a build argument, would have to be in the target too.
    assert built.keys() == {"path", "tag", "nocache", "rm"}


def test_the_builder_of_the_sdk_can_read_the_dockerfile() -> None:
    """Bake and the tests use BuildKit, and would not notice what only it can read."""
    dockerfile = (DOCKER_DIR / "Dockerfile").read_text(encoding="utf-8")
    only_buildkit = (
        r"^#\s*syntax\s*="
        r"|^(RUN|COPY|ADD)\b.*\s--(mount|network|security|link|chmod|checksum|parents|exclude)\b"
        r"|^(RUN|COPY|ADD)\b.*<<"
        r"|\b(TARGET|BUILD)(PLATFORM|ARCH|OS|VARIANT)\b"
    )

    assert not re.search(only_buildkit, dockerfile, re.MULTILINE)


def test_the_privileged_storage_host_gets_what_python_gives(
    docker_client: MagicMock,
) -> None:
    start_storage_container("name", "net", _KEY, "rules")

    options = docker_client.containers.run.call_args.kwargs
    service = _SERVICES["storage-privileged"]
    assert service["privileged"] is options["privileged"]
    assert service["cgroup"] == options["cgroupns"]
    assert {*service["tmpfs"]} == {
        f"{path}:{flags}" if flags else path for path, flags in options["tmpfs"].items()
    }
    assert {v for v in service["volumes"] if not v.startswith("keys:")} == {
        f"{path}:{volume['bind']}" for path, volume in options["volumes"].items()
    }
    # An option added in Python needs its counterpart in compose.yaml, and a line above.
    assert options.keys() == {
        "detach",
        "name",
        "privileged",
        "cgroupns",
        "tmpfs",
        "volumes",
        "ports",
    }


def test_the_privileged_storage_host_is_set_up_as_python_does(
    docker_client: MagicMock,
) -> None:
    start_storage_container("name", "net", _KEY, "rules")

    calls = docker_client.containers.run.return_value.exec_run.call_args_list
    [(script, environment)] = [
        (call.args[0][1], call.kwargs["environment"])
        for call in calls
        if "/provision-storage-host.sh" in call.args[0]
    ]
    provision = (_ROOT / "demo/image/provision.sh").read_text(encoding="utf-8")
    assert f"bash {script} " in provision
    assert {*re.findall(r"\b(NBKP_\w+)=", provision)} == {*environment}


def test_the_unprivileged_storage_host_runs_what_python_runs(
    docker_client: MagicMock,
) -> None:
    start_unprivileged_storage_container("name", "net", _KEY)

    script = docker_client.containers.run.call_args.kwargs["command"][1]
    assert f"bash {script} " in _SERVICES["storage"]["command"][-1]


def test_only_one_container_of_the_demos_has_special_rights() -> None:
    rights = {
        "privileged",
        "cap_add",
        "devices",
        "device_cgroup_rules",
        "security_opt",
        "cgroup",
        "pid",
        "ipc",
        "userns_mode",
    }

    assert {name for name, s in _SERVICES.items() if rights & {*s}} == {
        "storage-privileged",
    }
    # Nor does another get a folder of the computer: only named volumes.
    assert all(
        re.match(r"\w[\w-]*:", volume)
        for name, service in _SERVICES.items()
        if name != "storage-privileged"
        for volume in service.get("volumes", [])
    )
