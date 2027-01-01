"""Tests for `iglootools-nbkp computer clean`: what is found, and what is left alone."""

import json
import os
import subprocess
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from iglootools_nbkp.computer.directories import find_temporary_directories
from iglootools_nbkp.computer.dockerleftovers import (
    LABEL,
    classify_containers,
    classify_images,
    classify_loop_devices,
    classify_networks,
    images_in_use,
)
from iglootools_nbkp.computer.everything import Deletion, delete_all
from iglootools_nbkp.computer.found import Found, FoundKind, Inventory, KeepReason
from iglootools_nbkp.computer.machines import (
    Machine,
    MachineDirs,
    classify_colima_machines,
    classify_test_machines,
    delete_colima_machine,
    list_machines,
    resolve_machine_dirs,
)
from iglootools_nbkp.computer.output import describe, format_kept

_ROOT = Path(__file__).resolve().parents[3]
_NOW = datetime(2026, 12, 26, 12, tzinfo=UTC)
_OLD = _NOW - timedelta(days=1)
_LABELS: dict[str, str] = {LABEL.partition("=")[0]: LABEL.partition("=")[2]}


def _container(
    name: str,
    state: str = "exited",
    created: datetime = _OLD,
    labels: dict[str, str] | None = None,
    image: str = "debian:13.8",
) -> dict[str, Any]:
    return {
        "Names": [f"/{name}"],
        "State": state,
        "Created": int(created.timestamp()),
        "Image": image,
        "ImageID": "sha256:1",
        "Labels": labels,
        "SizeRw": 5,
    }


def _kept(found: Sequence[Found]) -> dict[str, KeepReason | None]:
    return {each.name: each.keep for each in found}


class TestContainers:
    def test_nbkp_s_are_told_by_name_label_or_image(self) -> None:
        listed = [
            _container("nbkp-demo"),
            _container("nbkp-test-95646e8e3fea"),
            _container("gracious_elion", labels=_LABELS),
            _container("quizzical_kirch", image="nbkp-test-nosystemd:latest"),
            _container("lucid_volhard"),
            _container("nbkp-test-of-someone"),
        ]
        assert _kept(classify_containers(listed, _NOW)) == {
            "nbkp-demo": None,
            "nbkp-test-95646e8e3fea": None,
            "gracious_elion": None,
            "quizzical_kirch": None,
        }

    @pytest.mark.parametrize("state", ["running", "paused", "restarting"])
    def test_a_running_one_is_kept(self, state: str) -> None:
        [found] = classify_containers([_container("nbkp-demo", state)], _NOW)
        assert found.keep is KeepReason.RUNNING

    def test_a_recent_one_is_kept(self) -> None:
        recent = _container("nbkp-demo", "created", _NOW - timedelta(minutes=5))
        [found] = classify_containers([recent], _NOW)
        assert found.keep is KeepReason.RECENT

    def test_unlabeled_adds_only_the_stopped_ones_of_a_build(self) -> None:
        def step(
            name: str,
            state: str = "exited",
            created: datetime = _OLD,
            image: str = "sha256:2",
            command: str = "/bin/sh -c 'apt-get update'",
        ) -> dict[str, Any]:
            return {
                **_container(name, state, created, image=image),
                "Command": command,
            }

        listed = [
            step("lucid_volhard"),
            step("agitated_wu", "created", _NOW),
            step("keen_einstein", "running"),
            step("someones-database"),
            step("vigorous_wing", image="postgres:18"),
            step("stoic_einstein", command="postgres"),
        ]
        assert classify_containers(listed, _NOW) == []
        assert _kept(classify_containers(listed, _NOW, unlabeled=True)) == {
            "lucid_volhard": None,
            "agitated_wu": KeepReason.RECENT,
        }


def test_an_image_is_in_use_unless_its_container_is_deleted() -> None:
    listed = [_container("nbkp-demo"), _container("someones-database")]
    found = classify_containers(listed, _NOW)
    assert images_in_use(listed[:1], found) == frozenset()
    assert images_in_use(listed, found) == {"sha256:1"}


def test_a_network_is_kept_while_used_or_recent() -> None:
    def network(name: str, created: datetime, **containers: object) -> dict[str, Any]:
        return {
            "Name": name,
            "Created": created.isoformat(),
            "Containers": containers,
        }

    found = classify_networks(
        [
            network("nbkp-demo-net", _OLD),
            network("nbkp-test-8a550b84", _OLD, abc={}),
            network("nbkp-test-9f1be084", _NOW),
        ],
        _NOW,
    )
    assert _kept(found) == {
        "nbkp-demo-net": None,
        "nbkp-test-8a550b84": KeepReason.IN_USE,
        "nbkp-test-9f1be084": KeepReason.RECENT,
    }


def test_images_are_told_by_name_or_label_and_kept_while_used() -> None:
    def image(image_id: str, *tags: str, labelled: bool = False) -> dict[str, Any]:
        labels = _LABELS if labelled else None
        return {"Id": image_id, "RepoTags": [*tags], "Labels": labels, "Size": 7}

    found = classify_images(
        [
            image("sha256:1", "nbkp-demo-server:latest"),
            image(
                "sha256:1d",
                "ghcr.io/iglootools/nbkp-demo:latest",
            ),
            image("sha256:2", "nbkp-btrfs-test:latest"),
            image("sha256:3", "nbkp-test-nosystemd:latest"),
            image("sha256:4", labelled=True),
            image("sha256:5"),
            image("sha256:6", "debian:13.8"),
            image("sha256:7", "someone/nbkp-test-server:latest"),
        ],
        frozenset({"sha256:1"}),
        _NOW,
    )
    assert _kept(found) == {
        "nbkp-demo-server:latest": KeepReason.IN_USE,
        "ghcr.io/iglootools/nbkp-demo:latest": None,
        "nbkp-btrfs-test:latest": None,
        "nbkp-test-nosystemd:latest": None,
        "sha256:4": None,
    }


def test_unlabeled_adds_the_images_without_a_name() -> None:
    def image(
        image_id: str,
        created: datetime = _OLD,
        **names: list[str],
    ) -> dict[str, Any]:
        return {
            "Id": image_id,
            "Created": int(created.timestamp()),
            "Size": 7,
            **names,
        }

    listed = [
        image("sha256:1"),
        image("sha256:2", _NOW),
        image("sha256:3"),
        image("sha256:4", RepoTags=["debian:13.8"]),
        image("sha256:5", RepoDigests=["debian@sha256:5"]),
    ]
    in_use = frozenset({"sha256:3"})
    assert classify_images(listed, in_use, _NOW) == []
    assert _kept(classify_images(listed, in_use, _NOW, unlabeled=True)) == {
        "sha256:1": None,
        "sha256:2": KeepReason.RECENT,
        "sha256:3": KeepReason.IN_USE,
    }


@pytest.mark.parametrize(
    "dockerfile",
    [
        "nbkp/remote/testkit/dockerbuild/Dockerfile",
        "tests/_runtime/docker_nosystemd/Dockerfile",
        "tests/_runtime/shared/local_volumes_container/Dockerfile",
    ],
)
def test_an_image_is_labelled_before_any_other_step(dockerfile: str) -> None:
    lines = (_ROOT / dockerfile).read_text(encoding="utf-8").splitlines()
    steps = [line for line in lines if line and not line.startswith(("#", " "))]
    last_stage = max(i for i, line in enumerate(steps) if line.startswith("FROM "))
    assert steps[last_stage + 1] == f"LABEL {LABEL}"


def test_loop_devices_are_kept_while_a_container_runs() -> None:
    listing = (
        "/dev/loop0 /srv/btrfs-backups.img\n"
        "/dev/loop1 /var/lib/nbkp-test/luks.img (deleted)\n"
        "/dev/loop2 /home/someone/disk.img\n"
        "/dev/loop3 /srv/someone.img\n"
    )
    stopped, running = (
        Found(FoundKind.CONTAINER, "nbkp-demo", keep=keep)
        for keep in (None, KeepReason.RUNNING)
    )
    assert _kept(classify_loop_devices(listing, [stopped])) == {
        "/dev/loop0": None,
        "/dev/loop1": None,
    }
    assert _kept(classify_loop_devices(listing, [stopped, running])) == {
        "/dev/loop0": KeepReason.IN_USE,
        "/dev/loop1": KeepReason.IN_USE,
    }


@pytest.fixture
def dirs(tmp_path: Path) -> MachineDirs:
    return resolve_machine_dirs({}, tmp_path, "darwin")


def _write(path: Path, text: str = "x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path.parent


class TestTestMachines:
    def test_a_stopped_one_goes_with_what_a_checkout_knows_of_it(
        self,
        tmp_path: Path,
        dirs: MachineDirs,
    ) -> None:
        stopped, running = (
            _write(tmp_path / ".cache/test-machine" / number / "port")
            for number in ("0", "1")
        )
        machines = [
            Machine("nbkp-test-machine-0", is_running=False),
            Machine("nbkp-test-machine-1", is_running=True),
        ]
        found = classify_test_machines(machines, dirs, [tmp_path])
        assert _kept(found) == {
            "nbkp-test-machine-0": None,
            "nbkp-test-machine-1": KeepReason.RUNNING,
            str(stopped): None,
        }
        assert running.exists()

    def test_only_their_ubuntu_is_found_among_the_downloads(
        self,
        dirs: MachineDirs,
    ) -> None:
        cache = dirs.lima_cache / "download/by-url-sha256"
        host = "https://cloud-images.ubuntu.com/releases"
        ours = _write(cache / "a/url", f"{host}/ubuntu-26.04-server-cloudimg-arm64.img")
        _write(cache / "b/url", f"{host}/ubuntu-24.04-server-cloudimg-arm64.img")
        other = Machine("default", is_running=False)
        assert _kept(classify_test_machines([], dirs, [])) == {str(ours): None}
        assert _kept(classify_test_machines([other], dirs, [])) == {
            str(ours): KeepReason.SHARED,
        }


def test_colima_s_downloads_are_kept_for_other_machines(dirs: MachineDirs) -> None:
    downloads = str(_write(dirs.colima_cache / "caches/image"))
    ours, other = (Machine(name, is_running=False) for name in ("nbkp", "default"))
    assert _kept(classify_colima_machines([ours], dirs)) == {
        "nbkp": None,
        downloads: None,
    }
    assert _kept(classify_colima_machines([ours, other], dirs)) == {
        "nbkp": None,
        downloads: KeepReason.SHARED,
    }


class FakeColima:
    """Runs `colima` with one machine, whose status is *status*."""

    def __init__(self, status: str) -> None:
        self.status = status
        self.commands: list[Sequence[str]] = []

    def __call__(self, command: Sequence[str]) -> str:
        self.commands.append(command)
        return json.dumps({"name": "nbkp", "status": self.status}) + "\n"


def test_no_machine_is_an_empty_list() -> None:
    assert list_machines("limactl", run=lambda _: "") == []


@pytest.mark.parametrize(("status", "is_deleted"), [("Stopped", 1), ("Running", 0)])
def test_a_colima_machine_started_meanwhile_is_not_deleted(
    status: str,
    is_deleted: int,
) -> None:
    colima = FakeColima(status)
    delete_colima_machine("nbkp", run=colima)
    deletions = [["colima", "delete", "nbkp", "--data", "--force"]] * is_deleted
    assert colima.commands[1:] == deletions


def test_temporary_directories_are_kept_while_used_or_recent(tmp_path: Path) -> None:
    for name in ("nbkp-demo-a", "nbkp-demo.b", "nbkp-test-ssh-c", "nbkp-logs"):
        (tmp_path / name).mkdir()
        os.utime(tmp_path / name, (_OLD.timestamp(), _OLD.timestamp()))
    (tmp_path / "nbkp-test-ssh-d").mkdir()
    os.utime(tmp_path / "nbkp-test-ssh-d", (_NOW.timestamp(), _NOW.timestamp()))

    def find(*, is_demo_running: bool) -> dict[str, KeepReason | None]:
        found = find_temporary_directories(
            tmp_path,
            _NOW,
            is_demo_running=is_demo_running,
        )
        return {Path(name).name: keep for name, keep in _kept(found).items()}

    tests = {"nbkp-test-ssh-c": None, "nbkp-test-ssh-d": KeepReason.RECENT}
    assert find(is_demo_running=False) == {
        "nbkp-demo-a": None,
        "nbkp-demo.b": None,
        **tests,
    }
    assert find(is_demo_running=True) == {
        "nbkp-demo-a": KeepReason.IN_USE,
        "nbkp-demo.b": KeepReason.IN_USE,
        **tests,
    }


class TestDeleting:
    def test_images_go_after_what_needs_them(self) -> None:
        kinds = [
            FoundKind.IMAGE,
            FoundKind.LOOP_DEVICE,
            FoundKind.NETWORK,
            FoundKind.CONTAINER,
        ]
        inventory = Inventory(tuple(Found(kind, "x") for kind in kinds))
        assert [each.kind for each in inventory.to_delete] == kinds[::-1]

    def test_a_failure_does_not_stop_the_others(self) -> None:
        broken, fine = (Found(FoundKind.TEST_MACHINE, name) for name in ("a", "b"))
        error = subprocess.CalledProcessError(1, "limactl")
        ended: list[Deletion] = []

        def delete(found: Found) -> None:
            if found == broken:
                raise error

        deletions = delete_all([broken, fine], on_end=ended.append, delete=delete)
        assert deletions == ended == [Deletion(broken, error), Deletion(fine)]


def test_what_runs_is_reported_with_the_command_that_stops_it() -> None:
    found = Found(FoundKind.TEST_MACHINE, "nbkp-test-machine-0", 1, KeepReason.RUNNING)
    assert "'limactl stop nbkp-test-machine-0'" in format_kept(found)


def test_an_untagged_image_is_described_by_its_short_id() -> None:
    found = Found(FoundKind.IMAGE, f"sha256:{'ab' * 32}")
    assert describe(found) == "image abababababab (untagged)"
