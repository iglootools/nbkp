"""The ``nbkp disks`` command group: setting drives up, checking and mounting them."""

import typer

from nbkp.disks.cli.add_cmd import add_cmd
from nbkp.disks.cli.check_cmd import check_cmd
from nbkp.disks.cli.check_script_cmd import check_script_cmd
from nbkp.disks.cli.compact_cmd import compact_cmd
from nbkp.disks.cli.create_script_cmd import create_script_cmd
from nbkp.disks.cli.detect_cmd import detect_cmd
from nbkp.disks.cli.fix_script_cmd import fix_script_cmd
from nbkp.disks.cli.list_cmd import list_cmd
from nbkp.disks.cli.mount_cmd import mount_cmd
from nbkp.disks.cli.status_cmd import status_cmd
from nbkp.disks.cli.umount_cmd import umount_cmd

app = typer.Typer(
    name="disks",
    help="Set up, check, mount and unmount the drives",
    no_args_is_help=True,
)

# Registration order is the order commands are listed in `--help` and in the
# generated CLI reference, so it follows the disk lifecycle rather than the
# alphabet.
app.command("list")(list_cmd)
app.command("add")(add_cmd)
app.command("detect")(detect_cmd)
app.command("create-script")(create_script_cmd)
app.command("check")(check_cmd)
app.command("check-script")(check_script_cmd)
app.command("fix-script")(fix_script_cmd)
app.command("mount")(mount_cmd)
app.command("umount")(umount_cmd)
app.command("status")(status_cmd)
app.command("compact")(compact_cmd)
