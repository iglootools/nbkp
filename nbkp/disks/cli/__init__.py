"""The ``nbkp disks`` command group: checking and mounting the drives."""

import typer

from nbkp.disks.cli.check_cmd import check_cmd
from nbkp.disks.cli.check_script_cmd import check_script_cmd
from nbkp.disks.cli.mount_cmd import mount_cmd
from nbkp.disks.cli.status_cmd import status_cmd
from nbkp.disks.cli.umount_cmd import umount_cmd

app = typer.Typer(
    name="disks",
    help="Check, mount and unmount the drives",
    no_args_is_help=True,
)

# Registration order is the order commands are listed in `--help` and in the
# generated CLI reference, so it follows the disk lifecycle rather than the
# alphabet.
app.command("check")(check_cmd)
app.command("check-script")(check_script_cmd)
app.command("mount")(mount_cmd)
app.command("umount")(umount_cmd)
app.command("status")(status_cmd)
