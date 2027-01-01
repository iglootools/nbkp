"""
Integration tests: the disk images that ``disks create-script`` makes.

Each of its volumes is mounted, written to and checked, and nothing is left open.
"""

import uuid
from collections.abc import Generator
from pathlib import Path

import pytest
from pydantic import SecretStr

from nbkp.config import Config, SshEndpoint
from nbkp.disks.create import CreationKind, plan_creation
from nbkp.disks.output import mount_failure_detail
from nbkp.disks.session import managed_mount
from nbkp.mountengine.udisks.drive_create import NEW_IMAGE_SUFFIX
from nbkp.remote.resolution import resolve_all_endpoints
from nbkp.remote.testkit.throwaway import run_as_root
from tests._runtime import Capability
from tests._storage_fixtures import ssh_run
from tests._storage_fixtures.drives import assert_all_match
from tests._storage_fixtures.layouts import (
    LUKS,
    PASSPHRASE,
    VERACRYPT,
    Mounts,
    creation_script,
    image_config,
    run_image_creation,
)

pytestmark = pytest.mark.needs(Capability.THROWAWAY_DISKS)


def _new() -> str:
    return str(uuid.uuid4())


def _new_short() -> str:
    digits = uuid.uuid4().hex[:8]
    return f"{digits[:4]}-{digits[4:]}"


def _alone(filesystem: str, size: str, **fields: object) -> Mounts:
    return {"docs": {**fields, "drive": {"filesystem": filesystem, "size": size}}}


def _logical_volumes(group: str, **outer: object) -> Mounts:
    return {
        name: {
            **outer,
            "logical_volume": f"nbkp-new-{group}/my-{name}",
            "drive": {"filesystem": "ext4", "size": "40MiB"},
        }
        for name in ("docs", "photos")
    }


# The polkit rule of the storage host names the LUKS volumes that nbkp may look into.
_LUKS_WITH_PARTITIONS = "70617274-0000-4000-8000-000000000010"


def _inner_partitions(**outer: object) -> Mounts:
    return {
        name: {
            **outer,
            "volume_uuid": _new(),
            "drive": {"filesystem": "ext4", "size": "40MiB"},
        }
        for name in ("docs", "photos")
    }


def _side_by_side() -> Mounts:
    return {
        "plain": {
            "device_uuid": _new(),
            "drive": {"filesystem": "ext4", "size": "20MiB"},
        },
        "shared": {
            "device_uuid": _new(),
            "encryption": LUKS,
            "drive": {"filesystem": "exfat", "size": "40MiB"},
        },
        "secret": {
            "device_uuid": _new(),
            "encryption": LUKS,
            "drive": {"filesystem": "ext4", "size": "40MiB"},
        },
    }


_needs_lvm = pytest.mark.needs(Capability.REMOTE_LVM)
_needs_inner = pytest.mark.needs(Capability.REMOTE_INNER_PARTITIONS)
_needs_veracrypt = pytest.mark.needs(Capability.REMOTE_VERACRYPT)

_LAYOUTS = [
    pytest.param(_alone("ext4", "16MiB", device_uuid=_new()), id="ext4"),
    pytest.param(_alone("btrfs", "128MiB", device_uuid=_new()), id="btrfs"),
    pytest.param(_alone("xfs", "320MiB", device_uuid=_new()), id="xfs"),
    pytest.param(_alone("exfat", "16MiB", device_uuid=_new_short()), id="exfat"),
    pytest.param(
        _alone("ext4", "40MiB", device_uuid=_new(), encryption=LUKS),
        id="luks",
    ),
    pytest.param(
        _alone("ext4", "16MiB", encryption=VERACRYPT),
        id="veracrypt",
        marks=_needs_veracrypt,
    ),
    pytest.param(_side_by_side(), id="side-by-side"),
    pytest.param(_logical_volumes("plain"), id="lvm", marks=_needs_lvm),
    pytest.param(
        _logical_volumes("luks", device_uuid=_new(), encryption=LUKS),
        id="luks-lvm",
        marks=_needs_lvm,
    ),
    pytest.param(
        _logical_volumes("vc", encryption=VERACRYPT),
        id="veracrypt-lvm",
        marks=[_needs_veracrypt, _needs_lvm],
    ),
    pytest.param(
        _inner_partitions(device_uuid=_LUKS_WITH_PARTITIONS, encryption=LUKS),
        id="luks-partitions",
        marks=_needs_inner,
    ),
    pytest.param(
        _inner_partitions(encryption=VERACRYPT),
        id="veracrypt-partitions",
        marks=[_needs_veracrypt, _needs_inner],
    ),
]


@pytest.fixture
def image(storage_endpoint: SshEndpoint, image_prefix: str) -> Generator[str]:
    """Return where an image can be, which is removed after the test."""
    # What a user can name a file, and a shell can trip over.
    path = f"{image_prefix}it's new {uuid.uuid4().hex}.img"
    yield path
    ssh_run(storage_endpoint, ["rm", "-f", path, f"{path}{NEW_IMAGE_SUFFIX}"])


def _kinds(config: Config) -> set[CreationKind]:
    plan = plan_creation(config, resolve_all_endpoints(config))
    return {creation.kind for creation in plan}


def _use(endpoint: SshEndpoint, config: Config) -> None:
    """Write to each volume and check it, while nbkp has them mounted."""
    failures = list[object]()
    with managed_mount(
        config,
        resolve_all_endpoints(config),
        lambda _: SecretStr(PASSPHRASE),
        on_mount_end=lambda _, result: (
            failures.append(mount_failure_detail(result))
            if not result.success
            else None
        ),
    ) as (mounted, _):
        assert not failures
        paths = {str(volume.path) for volume in mounted.volumes.values()}
        assert len(paths) == len(config.volumes)
        for path in paths:
            # As the user of nbkp, who is not root.
            ssh_run(endpoint, ["touch", str(Path(path) / "file")])
        assert_all_match(endpoint, config)


def _assert_is_detached(endpoint: SshEndpoint, image: str) -> None:
    """Fail when a loop device keeps the image, under either of its names."""
    # Without waiting: the script and nbkp do that before they say that they are done.
    listed = ["/usr/sbin/losetup", "--noheadings", "-O", "BACK-FILE"]
    assert image not in ssh_run(endpoint, listed).stdout


@pytest.mark.parametrize("mounts", _LAYOUTS)
def test_an_image_is_created_as_the_config_says(
    mounts: Mounts,
    image: str,
    storage_endpoint: SshEndpoint,
) -> None:
    config = image_config(storage_endpoint, image, mounts)
    assert _kinds(config) == {CreationKind.READY}
    script = creation_script(config)

    code, said = run_image_creation(storage_endpoint, script)

    assert code == 0, said
    _assert_is_detached(storage_endpoint, image)
    assert _kinds(config) == {CreationKind.EXISTS}
    _use(storage_endpoint, config)
    _assert_is_detached(storage_endpoint, image)
    # Again: it asks nothing, and changes nothing.
    done = run_as_root(storage_endpoint, script)
    assert done.returncode == 0, done.stderr
    assert "already there" in done.stdout
    _use(storage_endpoint, config)


@pytest.mark.parametrize("mounts", _LAYOUTS)
def test_a_script_that_was_stopped_starts_the_image_over(
    mounts: Mounts,
    image: str,
    storage_endpoint: SshEndpoint,
) -> None:
    """Stopped once the last volume is formatted, by a power cut."""
    config = image_config(storage_endpoint, image, mounts)
    script = creation_script(config)
    # `clean_up` has no time to remove the file, only the kernel lets go of it.
    before, last, after = script.rpartition("    finish_image ")
    stopped = f"{before}    new_image=\n    stop stopped\n{last}{after}"
    code, said = run_image_creation(storage_endpoint, stopped)
    assert code == 1, said
    assert "stopped" in said
    _assert_is_detached(storage_endpoint, image)
    assert _kinds(config) == {CreationKind.UNFINISHED}

    code, said = run_image_creation(storage_endpoint, script)

    assert code == 0, said
    assert _kinds(config) == {CreationKind.EXISTS}
    _use(storage_endpoint, config)


def test_a_new_filesystem_that_is_busy_is_waited_for(
    image: str,
    storage_endpoint: SshEndpoint,
) -> None:
    """Something else looks at it as soon as it is mounted."""
    config = image_config(
        storage_endpoint,
        image,
        _alone("ext4", "16MiB", device_uuid=_new()),
    )
    script = creation_script(config)
    before, mounted, after = script.partition('    chown "$2:" "$root"\n')
    assert mounted

    code, said = run_image_creation(
        storage_endpoint,
        f'{before}{mounted}    (cd "$root" && exec sleep 2) & sleep 0.5\n{after}',
    )

    assert code == 0, said
    assert _kinds(config) == {CreationKind.EXISTS}


def test_a_script_that_fails_leaves_nothing(
    image: str,
    storage_endpoint: SshEndpoint,
) -> None:
    mounts = _alone("ext4", "40MiB", device_uuid=_new(), encryption=LUKS)
    config = image_config(storage_endpoint, image, mounts)
    before, last, after = creation_script(config).rpartition("    give_to ")

    code, said = run_image_creation(
        storage_endpoint,
        f"{before}    stop stopped\n{last}{after}",
    )

    assert code == 1, said
    _assert_is_detached(storage_endpoint, image)
    assert _kinds(config) == {CreationKind.READY}


@_needs_lvm
@pytest.mark.parametrize(
    ("mounts", "closing"),
    [
        pytest.param(_logical_volumes("plain"), "losetup --detach", id="plain"),
        pytest.param(
            _logical_volumes("luks", device_uuid=_new(), encryption=LUKS),
            "cryptsetup close",
            id="luks",
        ),
    ],
)
def test_volumes_that_the_host_activates_late_are_closed_too(
    mounts: Mounts,
    closing: str,
    image: str,
    storage_endpoint: SshEndpoint,
) -> None:
    """As udev does between the two steps that close them, on a host that is slow."""
    config = image_config(storage_endpoint, image, mounts)
    group = mounts["docs"]["logical_volume"].partition("/")[0]
    tool, argument = closing.split()
    # Once, just before the script closes what the group is on.
    late = f"""late=
{tool}() {{
    if [ "$1" = {argument} ] && [ -z "$late" ]; then
        late=yes
        vgchange --quiet --activate ay {group} >/dev/null
    fi
    command {tool} "$@"
}}
"""
    before, trap, after = creation_script(config).partition("trap clean_up EXIT\n")
    assert trap

    code, said = run_image_creation(storage_endpoint, f"{before}{late}{trap}{after}")

    assert code == 0, said
    _assert_is_detached(storage_endpoint, image)
    assert _kinds(config) == {CreationKind.EXISTS}


def test_an_image_that_stays_attached_is_an_error(
    image: str,
    storage_endpoint: SshEndpoint,
) -> None:
    """Something holds it for longer than the script waits."""
    mounts = _alone("ext4", "16MiB", device_uuid=_new())
    config = image_config(storage_endpoint, image, mounts)
    script = creation_script(config)
    attempts = '    for _ in $(seq 40); do\n        [ -n "$(losetup'
    assert script.count(attempts) == 1
    script = script.replace(attempts, attempts.replace("40", "2"))
    before, detach, after = script.partition("    detach_image || stop")
    assert detach

    code, said = run_image_creation(
        storage_endpoint,
        f'{before}    sleep 3 <"$image_loop" & sleep 0.5\n{detach}{after}',
    )

    assert code == 1, said
    assert "cannot be detached" in said
    assert _kinds(config) == {CreationKind.READY}
