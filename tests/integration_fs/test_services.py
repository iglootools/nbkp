"""Integration tests: using a service by hand, with the real rclone."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from nbkp.config import Config, CredentialProvider, RcloneService
from nbkp.config.testkit import write_config
from tests import rclone_config
from tests.rclone_config import Storage

_NBKP = str(Path(sys.executable).with_name("nbkp"))


@pytest.fixture
def config_path(tmp_path: Path, storage: Storage) -> Path:
    """Return a config whose service needs the password of an encrypted file."""
    cloud = tmp_path / "cloud"
    cloud.mkdir()
    (cloud / "photo.jpg").touch()
    config_file = tmp_path / "my files" / "rclone.conf"
    config_file.parent.mkdir()
    rclone_config.write_config(config_file, str(cloud), storage)
    return write_config(
        tmp_path,
        Config(
            credential_provider=CredentialProvider.ENV,
            services={
                "cloud": RcloneService(
                    slug="cloud",
                    type="rclone",
                    remote="cloud",
                    config_file=str(config_file),
                    credential_id="rclone-config",
                ),
            },
        ),
    )


def _run(*command: str) -> str:
    environ = {
        **os.environ,
        "NBKP_PASSPHRASE_RCLONE_CONFIG": rclone_config.PASSWORD,
        # What the developer's terminal may have must not be needed, nor win.
        "RCLONE_CONFIG_PASS": "wrong",
    }
    return subprocess.run(
        command,
        env=environ,
        capture_output=True,
        text=True,
        check=True,
    ).stdout


_LIST = ("rclone", "lsf", "--ask-password=false", "cloud:")


def test_exec_opens_the_encrypted_configuration(config_path: Path) -> None:
    listed = _run(
        *(_NBKP, "services", "exec", "cloud", "-c", str(config_path), "--", *_LIST),
    )

    assert listed == "photo.jpg\n"


def test_evaluated_env_opens_the_encrypted_configuration(config_path: Path) -> None:
    script = (
        'eval "$("$1" services env cloud --shell bash -c "$2")"; shift 2; exec "$@"'
    )

    listed = _run("bash", "-c", script, "bash", _NBKP, str(config_path), *_LIST)

    assert listed == "photo.jpg\n"
