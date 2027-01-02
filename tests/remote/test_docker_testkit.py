import socket
import stat
from collections.abc import Generator
from pathlib import Path
from unittest.mock import MagicMock, patch  # noqa: TID251 -- (a) the Docker SDK client

import docker.errors as docker_errors
import pytest
from docker.models.containers import ExecResult

from nbkp.remote.testkit.constants import NETWORK_NAME
from nbkp.remote.testkit.docker import (
    create_docker_network,
    generate_ssh_keypair,
    start_bastion_container,
    start_storage_container,
    start_unprivileged_storage_container,
)
from nbkp.remote.testkit.errors import DockerError, DockerErrorKind

_PUBLIC_KEY = "ssh-ed25519 AAAA nbkp-demo"


@pytest.fixture
def docker_client() -> MagicMock:
    client = MagicMock()
    container = client.containers.run.return_value
    container.ports = {"22/tcp": [{"HostPort": "32768"}]}
    container.exec_run.return_value = ExecResult(0, b"")
    return client


@pytest.fixture(autouse=True)
def use_docker_client(docker_client: MagicMock) -> Generator[None]:
    with patch(
        "nbkp.remote.testkit.docker.dockerlib.from_env",
        return_value=docker_client,
    ):
        yield


def _assert_free_on_loopback(
    ports: dict[str, tuple[str, int]],
    *container_ports: str,
) -> None:
    """Check that each port is published on one that a program can listen on."""
    assert ports.keys() == set(container_ports)
    for binding in ports.values():
        assert binding[0] == "127.0.0.1"
        # Never 0, for which Docker picks one that may be taken.
        assert binding[1] != 0
        socket.create_server(binding).close()
    assert len(set(ports.values())) == len(ports)


class TestStartContainer:
    def test_storage_publishes_its_ports_on_loopback_only(
        self,
        docker_client: MagicMock,
    ) -> None:
        port = start_storage_container("name", "net", _PUBLIC_KEY, "rules")

        assert port == 32768
        ports = docker_client.containers.run.call_args.kwargs["ports"]
        _assert_free_on_loopback(ports, "22/tcp", "3000/tcp")

    def test_unprivileged_storage_gets_no_special_right(
        self,
        docker_client: MagicMock,
    ) -> None:
        port = start_unprivileged_storage_container("name", "net", _PUBLIC_KEY)

        assert port == 32768
        options = docker_client.containers.run.call_args.kwargs
        _assert_free_on_loopback(options["ports"], "22/tcp", "3000/tcp")
        # Every other option is one that grants something.
        assert options.keys() == {"command", "detach", "name", "ports"}

    def test_bastion_publishes_ssh_on_loopback_only(
        self,
        docker_client: MagicMock,
    ) -> None:
        port = start_bastion_container("name", "net", _PUBLIC_KEY)

        assert port == 32768
        ports = docker_client.containers.run.call_args.kwargs["ports"]
        _assert_free_on_loopback(ports, "22/tcp")

    def test_a_failed_provisioning_reports_what_was_printed(
        self,
        docker_client: MagicMock,
    ) -> None:
        container = docker_client.containers.run.return_value
        container.exec_run.return_value = ExecResult(1, b"no dm-crypt\n")

        with pytest.raises(DockerError) as exc:
            start_storage_container("name", "net", _PUBLIC_KEY, "rules")

        assert exc.value.kind == DockerErrorKind.PROVISIONING_FAILED
        assert exc.value.detail == "no dm-crypt"


class TestNetworkRecreation:
    def _client_with_attached(self, error: Exception) -> MagicMock:
        client = MagicMock()
        old = client.networks.get.return_value
        old.attrs = {"Containers": {"stale": {}}}
        old.disconnect.side_effect = error
        return client

    def test_a_failed_disconnect_is_reported(self) -> None:
        """Regression: the APIError was swallowed with `pass`."""
        client = self._client_with_attached(docker_errors.APIError("refused"))
        with (
            patch("nbkp.remote.testkit.docker.dockerlib.from_env", return_value=client),
            pytest.raises(DockerError) as exc,
        ):
            create_docker_network()
        assert exc.value.kind == DockerErrorKind.REQUEST_FAILED
        assert "refused" in exc.value.detail
        client.networks.create.assert_not_called()

    def test_a_container_already_gone_is_not_an_error(self) -> None:
        client = self._client_with_attached(docker_errors.NotFound("gone"))
        with patch(
            "nbkp.remote.testkit.docker.dockerlib.from_env",
            return_value=client,
        ):
            assert create_docker_network() == NETWORK_NAME
        client.networks.get.return_value.remove.assert_called_once()


class TestSshKeypair:
    def test_private_key_is_readable_by_its_owner_only(self, tmp_path: Path) -> None:
        private_key, public_key = generate_ssh_keypair(tmp_path)
        assert stat.S_IMODE(private_key.parent.stat().st_mode) == 0o700
        assert stat.S_IMODE(private_key.stat().st_mode) == 0o600
        assert public_key.read_text().startswith("ssh-ed25519 ")
