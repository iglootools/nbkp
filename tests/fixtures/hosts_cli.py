"""Running the commands of ``nbkp hosts`` on a config with two hosts."""

from pathlib import Path

from typer.testing import Result

from nbkp.cli import app
from nbkp.clipboard import ClipboardFn
from nbkp.config import Config, RemoteVolume, SshEndpoint, UdisksMountConfig
from nbkp.config.testkit import write_sections
from nbkp.paste import UploadFn
from tests.fakes import FakeCommandRunner, fake_runtime
from tests.fixtures.cli import runner
from tests.fixtures.disks import encrypted_volume

_UUID = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"


def two_hosts() -> Config:
    return Config(
        ssh_endpoints={"nas": SshEndpoint(slug="nas", host="nas")},
        volumes={
            "enc": encrypted_volume(),
            "image": RemoteVolume(
                slug="image",
                ssh_endpoint="nas",
                mount=UdisksMountConfig(device_uuid=_UUID, image="/srv/docs.img"),
            ),
        },
    )


def invoke_hosts(
    tmp_path: Path,
    config: Config,
    command: str,
    *args: str,
    upload: UploadFn | None = None,
    copy_to_clipboard: ClipboardFn | None = None,
    is_terminal: bool = False,
    platform: str = "linux",
    run: FakeCommandRunner | None = None,
) -> Result:
    """Run ``nbkp hosts`` *command* on *config*, which it writes to *tmp_path*."""
    # Without the unset keys: `user: null` would win over the SSH config.
    dumped = config.model_dump(mode="json", by_alias=True, exclude_none=True)
    write_sections(tmp_path, dumped)
    return runner.invoke(
        app,
        ["hosts", command, *args, "-c", str(tmp_path)],
        obj=fake_runtime(
            local_user="alice",
            home=tmp_path,
            upload=upload,
            copy_to_clipboard=copy_to_clipboard,
            platform=platform,
            is_terminal=is_terminal,
            run=run,
        ),
    )
