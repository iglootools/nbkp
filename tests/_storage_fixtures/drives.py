"""What checks a drive on the storage host."""

from nbkp.config import Config, SshEndpoint
from nbkp.disks.check import (
    DriveCheck,
    DriveCheckKind,
    check_drives,
    check_failed,
    check_scripts,
)
from nbkp.mountengine.comparison import CheckOutcome, DriveField
from nbkp.remote.resolution import resolve_all_endpoints
from nbkp.remote.testkit.docker import ssh_exec


def check_both_ways(endpoint: SshEndpoint, config: Config) -> DriveCheck:
    """Check the only drive of *config*, and that the script comes to the same."""
    [check] = check_all_both_ways(endpoint, config)
    return check


def check_all_both_ways(endpoint: SshEndpoint, config: Config) -> list[DriveCheck]:
    """Check the drives of *config*, and that the script comes to the same."""
    resolved = resolve_all_endpoints(config)
    checks = check_drives(config, resolved)
    [script] = check_scripts(config, resolved).values()
    second = ssh_exec(endpoint, script, check=False)
    assert second.returncode == int(check_failed(checks)), second.stdout + second.stderr
    assert not second.stderr
    return checks


def assert_all_match(endpoint: SshEndpoint, config: Config) -> None:
    """Check that nothing of *config*, which is mounted, differs from its drives."""
    for check in check_all_both_ways(endpoint, config):
        assert check.kind is DriveCheckKind.CHECKED, check
        # A VeraCrypt volume looks like random data, so its encryption is not checked.
        not_ok = {f for f, o in outcomes(check).items() if o is not CheckOutcome.OK}
        assert not_ok <= {DriveField.ENCRYPTION}, check
        assert not check_failed([check]), check


def outcomes(check: DriveCheck) -> dict[DriveField, CheckOutcome]:
    """Return what each thing in the config came to."""
    return {field.field: field.outcome for field in check.fields}
