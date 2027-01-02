"""What ``syncs init`` finds missing on each volume, and creating it."""

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from enum import StrEnum, auto

from nbkp.config import (
    Config,
    InPlaceSnapshotSyncConfig,
    SnapshotMode,
    SyncEndpoint,
    Volume,
    VolumeSlug,
)
from nbkp.disks import DeviceProbeError, check_failed, engine_of, read_drive
from nbkp.remote.dispatch import VolumeCommandRunner, run_on_volume
from nbkp.remote.endpoints import ResolvedEndpoints, location_excluded
from nbkp.remote.errors import describe_error, ssh_connection_errors
from nbkp.syncsetup.script import (
    WRONG_PLACE_EXIT,
    Step,
    StepOutcome,
    destination_steps,
    generate_script,
    locate_script,
    source_steps,
    volume_step,
)


class VolumeInitKind(StrEnum):
    """Whether a volume could be prepared and, if not, why."""

    READY = auto()
    """See its steps."""
    NOT_MOUNTED = auto()
    WRONG_DRIVE = auto()
    """Its drive is not what the config says."""
    NO_FOLDER = auto()
    """Nothing is at its path."""
    ON_SYSTEM_DISK = auto()
    """It is on the disk of the system, as is every path where nothing is mounted."""
    MOVED = auto()
    """Another disk was there right after."""
    UNREACHABLE = auto()
    FAILED = auto()


AWAY = frozenset({VolumeInitKind.NOT_MOUNTED, VolumeInitKind.UNREACHABLE})
"""The volumes that are not there now, which is not a failure."""


@dataclass(frozen=True)
class StepResult:
    """What became of a step, with the error when it failed."""

    step: Step
    outcome: StepOutcome
    error: str = ""


@dataclass(frozen=True)
class VolumeInit:
    """What ``syncs init`` found, or did, on one volume."""

    volume_slug: VolumeSlug
    kind: VolumeInitKind
    path: str | None = None
    steps: tuple[StepResult, ...] = ()
    detail: str | None = None


def init_failed(results: Sequence[VolumeInit]) -> bool:
    """Return whether something is left that nbkp cannot do."""
    done = {StepOutcome.THERE, StepOutcome.MISSING, StepOutcome.CREATED}
    return any(
        result.kind not in {VolumeInitKind.READY, *AWAY}
        or any(step.outcome not in done for step in result.steps)
        for result in results
    )


def volumes_to_init(
    config: Config,
    names: Collection[VolumeSlug] | None = None,
) -> list[VolumeSlug]:
    """Return the volumes that an enabled sync uses, less those not in *names*."""
    used = dict.fromkeys(
        endpoint.volume
        for sync in config.syncs.values()
        if sync.enabled
        for endpoint in config.endpoints_of(sync)
    )
    return [slug for slug in used if names is None or slug in names]


def init_volumes(
    config: Config,
    resolved: ResolvedEndpoints,
    volumes: Collection[VolumeSlug],
    *,
    apply: bool,
    system_disk: Collection[VolumeSlug] = (),
    run: VolumeCommandRunner = run_on_volume,
) -> list[VolumeInit]:
    """
    Look at what each of *volumes* needs for its syncs, and create it with *apply*.

    The drives must be mounted, with their paths in *config*. Those of *system_disk*
    are meant to be on the disk of the system.
    """
    return [
        _init(
            config.volumes[slug],
            _steps(config, slug),
            resolved,
            apply=apply,
            system_disk=slug in system_disk,
            run=run,
        )
        for slug in volumes
    ]


def _steps(config: Config, volume: VolumeSlug) -> list[Step]:
    syncs = [sync for sync in config.syncs.values() if sync.enabled]
    sources = {sync.source for sync in syncs}
    destinations = {config.destination_slug(sync) for sync in syncs}
    captured_by = {
        sync.source: config.sync_endpoints[sync.destination].snapshot_mode
        for sync in syncs
        if isinstance(sync, InPlaceSnapshotSyncConfig)
    }
    return [
        volume_step(),
        *(
            step
            for slug, endpoint in config.sync_endpoints.items()
            if endpoint.volume == volume
            for step in _endpoint_steps(
                endpoint,
                is_source=slug in sources,
                is_destination=slug in destinations,
                captured_by=captured_by.get(slug, "none"),
            )
        ),
    ]


def _endpoint_steps(
    endpoint: SyncEndpoint,
    *,
    is_source: bool,
    is_destination: bool,
    captured_by: SnapshotMode,
) -> list[Step]:
    if is_destination:
        return destination_steps(
            endpoint,
            is_source=is_source,
            captured_by=captured_by,
        )
    return source_steps(endpoint.subdir or ".") if is_source else []


@dataclass(frozen=True)
class _Place:
    """Where the path of a volume leads, as :func:`locate_script` says."""

    real_path: str
    location: str
    system: frozenset[str]
    has_marker: bool

    @property
    def is_mountpoint(self) -> bool:
        return self.location.endswith(f" {self.real_path}")


def _init(
    volume: Volume,
    steps: Sequence[Step],
    resolved: ResolvedEndpoints,
    *,
    apply: bool,
    system_disk: bool,
    run: VolumeCommandRunner,
) -> VolumeInit:
    slug = volume.slug
    if location_excluded(volume, resolved):
        return VolumeInit(slug, VolumeInitKind.UNREACHABLE, detail="excluded")
    try:
        # First: a disk that holds another drive is not a drive that is away.
        drive = read_drive(volume, resolved, run=run)
        if drive is not None and check_failed([drive]):
            return VolumeInit(slug, VolumeInitKind.WRONG_DRIVE, volume.path)
        if volume.path is None:
            return VolumeInit(slug, VolumeInitKind.NOT_MOUNTED)
        # Before the UUID is looked up: the script then finds the same place, or stops.
        place = _locate(volume, volume.path, resolved, run)
        if place is None:
            return VolumeInit(slug, VolumeInitKind.NO_FOLDER, volume.path)
        refusal = _refusal(volume, place, resolved, system_disk=system_disk, run=run)
        if refusal is not None:
            return VolumeInit(slug, refusal, volume.path)
        script = generate_script(volume.path, place.location, steps, apply=apply)
        done = run(["sh", "-c", script], volume, resolved)
    except DeviceProbeError as e:
        return VolumeInit(slug, VolumeInitKind.FAILED, volume.path, detail=str(e))
    except ssh_connection_errors() as e:
        detail = describe_error(e)
        return VolumeInit(slug, VolumeInitKind.UNREACHABLE, detail=detail)
    match done.returncode:
        case 0:
            results = _read_results(steps, done.stdout)
            return VolumeInit(slug, VolumeInitKind.READY, volume.path, results)
        case code if code == WRONG_PLACE_EXIT:
            return VolumeInit(slug, VolumeInitKind.MOVED, volume.path)
        case _:
            detail = done.stderr.strip()
            return VolumeInit(slug, VolumeInitKind.FAILED, volume.path, detail=detail)


def _locate(
    volume: Volume,
    path: str,
    resolved: ResolvedEndpoints,
    run: VolumeCommandRunner,
) -> _Place | None:
    """Return where *path* leads, ``None`` when nothing is there."""
    done = run(["sh", "-c", locate_script(), "sh", path], volume, resolved)
    match done.returncode, done.stdout.splitlines():
        case 0, [real_path, location, root, home, marker] if location:
            return _Place(
                real_path=real_path,
                location=location,
                system=frozenset({root, home}),
                has_marker=marker == "yes",
            )
        case 0, _:
            message = "df"
            raise DeviceProbeError(message, 0, f"it does not say where {path} is")
        case _:
            return None


def _refusal(
    volume: Volume,
    place: _Place,
    resolved: ResolvedEndpoints,
    *,
    system_disk: bool,
    run: VolumeCommandRunner,
) -> VolumeInitKind | None:
    """Return why nothing may be written at *place*, ``None`` when it is the volume."""
    if volume.mount is None:
        # Its marker says that somebody already told it from an empty mountpoint.
        if place.has_marker or system_disk or place.location not in place.system:
            return None
        return VolumeInitKind.ON_SYSTEM_DISK
    state = engine_of(volume.mount).check(
        volume,
        resolved,
        tools=None,
        observation=None,
        run=run,
    )
    is_there = (
        state.mounted is True
        and state.effective_path in {volume.path, place.real_path}
        and place.is_mountpoint
    )
    return None if is_there else VolumeInitKind.NOT_MOUNTED


def _read_results(steps: Sequence[Step], output: str) -> tuple[StepResult, ...]:
    lines = [line.split(" ", 2) for line in output.splitlines()]
    said = {int(number): (outcome, error) for number, outcome, error in lines}
    return tuple(
        StepResult(step, StepOutcome(outcome), error.strip())
        for number, step in enumerate(steps)
        for outcome, error in [said[number]]
    )
