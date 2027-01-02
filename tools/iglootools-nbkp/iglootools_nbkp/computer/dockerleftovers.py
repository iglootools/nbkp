"""What the tests and the demo leave in Docker, in the engine they use."""

import re
from collections.abc import Mapping, Sequence
from contextlib import closing
from datetime import UTC, datetime
from typing import Any

import docker as dockerlib
from docker.errors import ContainerError, DockerException

from iglootools_nbkp.computer.found import Found, FoundKind, KeepReason, is_recent
from nbkp.remote.testkit.constants import (
    BASTION_CONTAINER_NAME,
    NETWORK_NAME,
    REMOTE_BTRFS_ENCRYPTED_PATH,
    REMOTE_BTRFS_PATH,
    REMOTE_MULTI_DEVICE_PATH,
    REMOTE_NTFS_PATH,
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
    r"nbkp-(test-[\w.-]+|demo-server|local-volumes-test|btrfs-test):[\w.-]+"
    # Of demo/compose.yaml.
    r"|ghcr\.io/iglootools/nbkp-demo:[\w.-]+",
)
_COMPOSE_NETWORKS = ("nbkp-demo-compose_demo", "nbkp-demo-compose_demo-privileged")
"""Of demo/compose.yaml. Its containers have the label of their image."""
_RANDOM_NAME = re.compile(r"[a-z]+_[a-z]+\d?")
"""The name Docker gives a container that is created without one."""
_VOLUMES = (
    REMOTE_BTRFS_PATH,
    REMOTE_BTRFS_ENCRYPTED_PATH,
    REMOTE_XFS_PATH,
    REMOTE_NTFS_PATH,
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


def find_docker_leftovers(now: datetime, *, unlabeled: bool = False) -> list[Found]:
    """
    List what Docker has of nbkp's. Raises DockerException when it cannot.

    With *unlabeled*, also what any project's builds left, which has no name: that of
    ours from before the label cannot be told from the rest.
    """
    with closing(dockerlib.from_env()) as client:
        api = client.api
        listed = api.containers(all=True, size=True)
        containers = classify_containers(listed, now, unlabeled=unlabeled)
        networks = [
            api.inspect_network(network["Id"])
            for network in api.networks()
            if _is_network(network["Name"])
        ]
        images = api.images()
        return [
            *containers,
            *classify_networks(networks, now),
            *_find_loop_devices(client, containers, images),
            *classify_images(
                images,
                images_in_use(listed, containers),
                now,
                unlabeled=unlabeled,
            ),
        ]


def classify_containers(
    listed: Sequence[Listed],
    now: datetime,
    *,
    unlabeled: bool = False,
) -> list[Found]:
    """Return nbkp's containers among those *listed*, and any build's if *unlabeled*."""
    return [
        Found(
            FoundKind.CONTAINER,
            name,
            container.get("SizeRw") or 0,
            _keep_container(container, now),
        )
        for container in listed
        for name in (_container_name(container),)
        if name in _DEMO_CONTAINERS
        or _TEST_NAME.fullmatch(name)
        or _is_labelled(container)
        # testcontainers names none of its containers.
        or _IMAGE.fullmatch(container["Image"])
        or (unlabeled and _is_build_step(container))
    ]


def _container_name(container: Listed) -> str:
    name: object = container["Names"][0]
    return str(name).removeprefix("/")


def _is_build_step(container: Listed) -> bool:
    """
    Tell whether a build left *container*, for any project.

    Strict, as another project's stopped container may hold data: a build gives it no
    name, and starts a shell in an image it only knows by ID.
    """
    return (
        container["State"] in {"created", "exited", "dead"}
        and _RANDOM_NAME.fullmatch(_container_name(container)) is not None
        and str(container["Image"]).startswith("sha256:")
        and str(container["Command"]).startswith("/bin/sh -c ")
    )


def _keep_container(container: Listed, now: datetime) -> KeepReason | None:
    if container["State"] not in {"created", "exited", "dead"}:
        return KeepReason.RUNNING
    elif is_recent(datetime.fromtimestamp(container["Created"], UTC), now):
        return KeepReason.RECENT
    else:
        return None


def images_in_use(listed: Sequence[Listed], found: Sequence[Found]) -> frozenset[str]:
    """Return the IDs of the images of the containers *listed* that stay."""
    deleted = {each.name for each in found if each.keep is None}
    return frozenset(
        container["ImageID"]
        for container in listed
        if _container_name(container) not in deleted
    )


def _is_labelled(listed: Listed) -> bool:
    key, value = LABEL.split("=")
    return bool((listed.get("Labels") or {}).get(key) == value)


def _is_network(name: str) -> bool:
    return (
        name in {NETWORK_NAME, *_COMPOSE_NETWORKS}
        or _TEST_NAME.fullmatch(name) is not None
    )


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


def classify_images(
    listed: Sequence[Listed],
    in_use: frozenset[str],
    now: datetime,
    *,
    unlabeled: bool = False,
) -> list[Found]:
    """
    Return nbkp's images among those *listed*, and any untagged one if *unlabeled*.

    They are kept when their ID is *in_use*.
    """
    return [
        Found(
            FoundKind.IMAGE,
            name,
            image["Size"],
            _keep_image(image, in_use, now),
        )
        for image in listed
        for name in _names(image, unlabeled=unlabeled)
    ]


def _keep_image(
    image: Listed,
    in_use: frozenset[str],
    now: datetime,
) -> KeepReason | None:
    if image["Id"] in in_use:
        return KeepReason.IN_USE
    # Another project's build may be about to use it.
    elif _is_unlabeled(image) and is_recent(
        datetime.fromtimestamp(image["Created"], UTC),
        now,
    ):
        return KeepReason.RECENT
    else:
        return None


def _is_unlabeled(image: Listed) -> bool:
    return not (_tags(image) or _is_labelled(image))


def _tags(image: Listed) -> list[str]:
    return [tag for tag in image.get("RepoTags") or () if tag != "<none>:<none>"]


def _names(image: Listed, *, unlabeled: bool = False) -> list[str]:
    """Return the names of ours that *image* has, or its ID when it has no name."""
    # One pulled by digest has no tag either, but does have a name.
    is_any_builds = unlabeled and not image.get("RepoDigests")
    if tags := _tags(image):
        return [tag for tag in tags if _IMAGE.fullmatch(tag)]
    else:
        return [image["Id"]] if _is_labelled(image) or is_any_builds else []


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
    containers = classify_containers(listed, datetime.now(UTC))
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
    "images_in_use",
]
