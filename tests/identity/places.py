"""Real folders that stand for drives, and the commands that tell which is which."""

import json
from pathlib import Path
from subprocess import CompletedProcess
from typing import Any
from uuid import UUID

from typer.testing import Result

from nbkp.cli import app
from nbkp.config import (
    Config,
    LocalVolume,
    RsyncSyncConfig,
    SyncEndpoint,
    SyncEndpointSlug,
    Volume,
    VolumeSlug,
)
from nbkp.config.testkit import write_config
from nbkp.lockfile import Lock, read_lock_file
from nbkp.remote.dispatch import VolumeCommandRunner
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.sentinel import Sentinel, parse_sentinel
from tests.fakes import FakeCommandRunner, FakeRsync, fake_runtime
from tests.fixtures.cli import runner
from tests.fixtures.shell import run_shell


class PlacesSetup:
    """Two folders of a laptop, each copied to one of a drive, all in a directory."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.config_dir = root / "config"
        self.run: VolumeCommandRunner = run_shell
        self.rsync = FakeRsync()
        self.write_config = True
        self.environ: dict[str, str] = {}
        for name in ("docs", "photos"):
            (root / "laptop" / name).mkdir(parents=True)
            (root / "laptop" / name / "a").touch()
        (root / "usb").mkdir()
        self.config = Config(
            volumes={
                slug: LocalVolume(slug=slug, path=str(root / slug))
                for slug in ("laptop", "usb")
            },
            sync_endpoints={
                slug: SyncEndpoint(slug=slug, volume=volume, subdir=subdir)
                for slug, volume, subdir in (
                    ("docs", "laptop", "docs"),
                    ("photos", "laptop", "photos"),
                    ("docs-copy", "usb", "docs"),
                    ("photos-copy", "usb", "photos"),
                )
            },
            syncs={
                slug: RsyncSyncConfig(
                    slug=slug,
                    source=slug,
                    destination=f"{slug}-copy",
                )
                for slug in ("docs", "photos")
            },
        )

    def init(self, *args: str) -> Result:
        allowed = [
            arg for v in self.config.volumes for arg in ("--allow-system-disk", v)
        ]
        return self.invoke("init", *allowed, *args)

    def init_all(self) -> None:
        """Give an id to everything, as a person who has looked."""
        names = [arg for v in self.config.volumes for arg in ("--volume", v)]
        result = self.init(*names)
        assert result.exit_code == 0, result.output

    def record(self, *args: str) -> Result:
        return self.invoke("lock", *args)

    def invoke(self, command: str, *args: str) -> Result:
        if self.write_config:
            self.config_dir.mkdir(exist_ok=True)
            write_config(self.config_dir, self.config)
        return runner.invoke(
            app,
            [*command.split(), "-c", str(self.config_dir), *args],
            obj=fake_runtime(run=self.run, rsync=self.rsync, environ=self.environ),
        )

    def statuses(self) -> dict[str, str]:
        """Return the status of each place, next to the lock."""
        result = self.record("-o", "json", "--dry-run")
        volumes: list[dict[str, Any]] = json.loads(result.stdout)["volumes"]
        return {p["name"]: p["status"] for v in volumes for p in v["places"]}

    def with_endpoints(self, **endpoints: SyncEndpoint) -> None:
        """Change some of the sync endpoints in the config."""
        changed = {**self.config.sync_endpoints, **endpoints}
        self.config = self.config.model_copy(update={"sync_endpoints": changed})

    def endpoint(self, name: str) -> SyncEndpoint:
        return self.config.sync_endpoints[SyncEndpointSlug(name)]

    @property
    def lock(self) -> Lock:
        return read_lock_file(self.config_dir / "nbkp.lock")

    def volume_id(self, name: str) -> UUID:
        return self.lock.volumes[VolumeSlug(name)].id

    def endpoint_id(self, name: str) -> UUID:
        return self.lock.sync_endpoints[SyncEndpointSlug(name)].id

    def sentinel(self, path: str) -> Sentinel | None:
        return parse_sentinel((self.root / path).read_text())


def run_with(probes: FakeCommandRunner) -> VolumeCommandRunner:
    """Return a runner of the scripts for real, with *probes* for the drives."""

    def run(
        cmd: list[str],
        volume: Volume,
        resolved_endpoints: ResolvedEndpoints,
        *,
        stdin: str | None = None,
        idempotent: bool = False,
    ) -> CompletedProcess[str]:
        runner = run_shell if cmd[0] == "sh" else probes
        return runner(
            cmd,
            volume,
            resolved_endpoints,
            stdin=stdin,
            idempotent=idempotent,
        )

    return run
