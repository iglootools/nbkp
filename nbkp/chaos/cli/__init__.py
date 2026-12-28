"""The ``nbkp chaos`` commands."""

import typer

from nbkp.chaos.cli.fault_cmds import (
    change_passphrase_cmd,
    clone_cmd,
    fill_cmd,
    pull_out_cmd,
    relabel_cmd,
    unplug_cmd,
)
from nbkp.chaos.cli.repair_cmd import repair_cmd
from nbkp.chaos.cli.run_cmd import run_cmd
from nbkp.chaos.cli.start_cmd import start_cmd
from nbkp.chaos.cli.stop_cmd import stop_cmd
from nbkp.chaos.cli.verify_cmd import verify_cmd

app = typer.Typer(
    name="chaos",
    help=(
        "Break a throwaway drive on purpose, to see how nbkp takes it.\n\n"
        "It is a file that stands for a drive, in a Docker container or a VM that"
        " `nbkp chaos start` makes on this machine. No command here touches a drive of"
        " yours, nor reads your config."
    ),
    no_args_is_help=True,
)

app.command("start")(start_cmd)
app.command("unplug")(unplug_cmd)
app.command("pull-out")(pull_out_cmd)
app.command("fill")(fill_cmd)
app.command("relabel")(relabel_cmd)
app.command("clone")(clone_cmd)
app.command("change-passphrase")(change_passphrase_cmd)
app.command("verify")(verify_cmd)
app.command("repair")(repair_cmd)
app.command("stop")(stop_cmd)
app.command("run")(run_cmd)
