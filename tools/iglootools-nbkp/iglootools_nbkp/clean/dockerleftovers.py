"""What the tests and the demo leave in Docker, in the engine they use."""

import re
from collections.abc import Mapping, Sequence
from contextlib import closing
from datetime import UTC, datetime
from typing import Any

import docker as dockerlib
from docker.errors import ContainerError, DockerException

from iglootools_nbkp.clean.found import Found, FoundKind, KeepReason, is_recent
from nbkp.remote.testkit.constants import (
    BASTION_CONTAINER_NAME,
    NETWORK_NAME,
    REMOTE_BTRFS_ENCRYPTED_PATH,
    REMOTE_BTRFS_PATH,
    REMOTE_MULTI_DEVICE_PATH,
    REMOTE_UNENCRYPTED_PATH,
    REMOTE_XFS_NO_REFLINK_PATH,
    REMOTE_XFS_PATH,
    STORAGE_CONTAINER_NAME,
)

type Listed = Mapping[str, Any]
"""An object as Docker's API lists it."""

LABEL = "io.github.iglootools.project=nbkp"
"""
What our Dockerfiles label their images with, right after FROM.

An image a later build replaced has no name, and neither has the container of a build
step. Both inherit the label, which then is all that tells them from other projects'.
"""

_DEMO_CONTAINERS = (STORAGE_CONTAINER_NAME, BASTION_CONTAINER_NAME)
_TEST_NAME = re.compile(r"nbkp-test-[0-9a-f]{8,12}")
"""The containers and networks of a test run."""
_IMAGE = re.compile(
    # The last one is of former versions, as are several that nbkp-test- matches.
    r"nbkp-(test-[\w.-]+|demo-server|local-volumes-test|btrfs-test):[\w.-]+",
)
_VOLUMES = (
    REMOTE_BTRFS_PATH,
    REMOTE_BTRFS_ENCRYPTED_PATH,
    REMOTE_XFS_PATH,
    REMOTE_XFS_NO_REFLINK_PATH,
    REMOTE_UNENCRYPTED_PATH,
    REMOTE_MULTI_DEVICE_PATH,
)
_LOOP_DEVICE = re.compile(
    r"(/dev/loop\d+)\s+"
    rf"(?:/var/lib/nbkp-test/[\w-]+|(?:{'|'.join(_VOLUMES)})(?:-\d)?)\.img\b",
)
"""A loop device on the disk image of a volume in one of our containers."""

_LIST_LOOPS = "losetup --list --noheadings --output NAME,BACK-FILE"


def find_docker_leftovers(now: datetime) -> list[Found]:
    """List what Docker has of nbkp's. Raises DockerException when it cannot."""
    with closing(dockerlib.from_env()) as client:
        api = client.api
        containers = classify_containers(api.containers(all=True, size=True), now)
        networks = [
            api.inspect_network(network["Id"])
            for network in api.networks()
            if _is_network(network["Name"])
        ]
        images = api.images()
        return [
            *(found for found, _ in containers),
            *classify_networks(networks, now),
            *_find_loop_devices(client, [found for found, _ in containers], images),
            *classify_images(images, _images_in_use(containers)),
        ]


def classify_containers(
    listed: Sequence[Listed],
    now: datetime,
) -> list[tuple[Found, str]]:
    """Return nbkp's containers among those *listed*, each with the ID of its image."""
    return [
        (
            Found(
                FoundKind.CONTAINER,
                name,
                container.get("SizeRw") or 0,
                _keep_container(container, now),
            ),
            container["ImageID"],
        )
        for container in listed
        for name in (container["Names"][0].removeprefix("/"),)
        if name in _DEMO_CONTAINERS
        or _TEST_NAME.fullmatch(name)
        or _is_labelled(container)
        # testcontainers names none of its containers.
        or _IMAGE.fullmatch(container["Image"])
    ]


def _keep_container(container: Listed, now: datetime) -> KeepReason | None:
    if container["State"] not in {"created", "exited", "dead"}:
        return KeepReason.RUNNING
    elif is_recent(datetime.fromtimestamp(container["Created"], UTC), now):
        return KeepReason.RECENT
    else:
        return None


def _images_in_use(containers: Sequence[tuple[Found, str]]) -> frozenset[str]:
    return frozenset(image for found, image in containers if found.keep is not None)


def _is_labelled(listed: Listed) -> bool:
    key, value = LABEL.split("=")
    return bool((listed.get("Labels") or {}).get(key) == value)


def _is_network(name: str) -> bool:
    return name == NETWORK_NAME or _TEST_NAME.fullmatch(name) is not None


def classify_networks(inspected: Sequence[Listed], now: datetime) -> list[Found]:
    """Return each of nbkp's networks, kept while a container is on it, or is due."""
    return [
        Found(FoundKind.NETWORK, network["Name"], keep=_keep_network(network, now))
        for network in inspected
    ]


def _keep_network(network: Listed, now: datetime) -> KeepReason | None:
    if network.get("Containers"):
        return KeepReason.IN_USE
    # A test run creates its network before its containers.
    elif is_recent(datetime.fromisoformat(network["Created"]), now):
        return KeepReason.RECENT
    else:
        return None


def classify_images(listed: Sequence[Listed], in_use: frozenset[str]) -> list[Found]:
    """Return nbkp's images among those *listed*, kept when their ID is *in_use*."""
    return [
        Found(
            FoundKind.IMAGE,
            name,
            image["Size"],
            KeepReason.IN_USE if image["Id"] in in_use else None,
        )
        for image in listed
        for name in _names(image)
    ]


def _names(image: Listed) -> list[str]:
    """Return the names of ours that *image* has, or its ID when it has no name."""
    tags = [tag for tag in image.get("RepoTags") or () if tag != "<none>:<none>"]
    if tags:
        return [tag for tag in tags if _IMAGE.fullmatch(tag)]
    else:
        return [image["Id"]] if _is_labelled(image) else []


def _find_loop_devices(
    client: dockerlib.DockerClient,
    containers: Sequence[Found],
    images: Sequence[Listed],
) -> list[Found]:
    # Only a container sees the kernel of Docker's VM, and only our images are sure to
    # have losetup. Without one, nothing says whether a device is left.
    image = _image_to_run(images)
    listing = "" if image is None else _run_as_root(client, image, _LIST_LOOPS)
    return classify_loop_devices(listing, containers)


def _image_to_run(images: Sequence[Listed]) -> str | None:
    """Return one of our images, with a name if any has: it is complete."""
    names = [name for image in images for name in _names(image)]
    return min(names, key=lambda name: name.startswith("sha256:"), default=None)


def classify_loop_devices(listing: str, containers: Sequence[Found]) -> list[Found]:
    """
    Return the devices of our containers in losetup's *listing*.

    Nothing tells the device of a removed container from that of a running one: with
    containerd's image store, losetup does not show its file as deleted. So all are
    kept while one of our *containers* runs.
    """
    is_one_running = any(found.keep is KeepReason.RUNNING for found in containers)
    return [
        Found(
            FoundKind.LOOP_DEVICE,
            name,
            keep=KeepReason.IN_USE if is_one_running else None,
        )
        for name in _LOOP_DEVICE.findall(listing)
    ]


def _run_as_root(client: dockerlib.DockerClient, image: str, command: str) -> str:
    """
    Run *command* in a privileged container of *image*, and return its output.

    Raises ContainerError when it fails.
    """
    # Detached, then read: run() itself returns nothing with Docker's `local` log
    # driver.
    container = client.containers.run(
        image,
        command=["-c", command],
        entrypoint="sh",
        privileged=True,
        network_mode="none",
        detach=True,
    )
    try:
        status = container.wait(timeout=60)["StatusCode"]
        output = str(container.logs(), "utf-8")
        if status != 0:
            raise ContainerError(container, status, command, image, output)
        return output
    finally:
        container.remove(force=True, v=True)


def delete_from_docker(found: Found) -> None:
    """
    Delete a container, a network, a loop device or an image.

    Never by force: Docker then refuses what was started or used since it was found.
    Raises DockerException when it does.
    """
    with closing(dockerlib.from_env()) as client:
        match found.kind:
            case FoundKind.CONTAINER:
                client.api.remove_container(found.name, v=True)
            case FoundKind.NETWORK:
                client.api.remove_network(found.name)
            case FoundKind.IMAGE:
                client.api.remove_image(found.name)
            case FoundKind.LOOP_DEVICE:
                _detach(client, found.name)
            case _:
                raise ValueError(found.kind)


def _detach(client: dockerlib.DockerClient, device: str) -> None:
    listed = client.api.containers()
    containers = [found for found, _ in classify_containers(listed, datetime.now(UTC))]
    images = client.api.images()
    image = _image_to_run(images)
    # Looked up again: a test run may have started meanwhile, and taken the device.
    left = _find_loop_devices(client, containers, images)
    if image is not None and Found(FoundKind.LOOP_DEVICE, device) in left:
        _run_as_root(client, image, f"losetup --detach {device}")


__all__ = [
    "LABEL",
    "DockerException",
    "classify_containers",
    "classify_images",
    "classify_loop_devices",
    "classify_networks",
    "delete_from_docker",
    "find_docker_leftovers",
]
