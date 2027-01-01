"""The keyring of a WSL2 distribution: GNOME's, on the bus that systemd starts."""

import subprocess


def unlock_keyring() -> None:
    """
    Start the keyring and unlock it, as docs/installation.md says to.

    The first time, that creates it with this password. One that is already running is
    locked, and storing a secret in it waits for a dialog: D-Bus starts it for any
    program that looks for a secret, such as gh.
    """
    # It fails when none is running.
    subprocess.run(["pkill", "gnome-keyring"], check=False)
    subprocess.run(
        ["gnome-keyring-daemon", "--unlock", "--components=secrets"],
        input="keyring-password",
        check=True,
        # The daemon stays, and would keep a pipe open.
        stdout=subprocess.DEVNULL,
        text=True,
    )
