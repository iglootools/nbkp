"""An encrypted folder to create, and where the script has it until it is done."""

from dataclasses import dataclass
from pathlib import PurePosixPath

NEW_FOLDER_SUFFIX = ".nbkp-new"
"""What the name of an encrypted folder ends with until all of it is there."""


GOCRYPTFS = "gocryptfs"

GOCRYPTFS_CONFIG_FILE = "gocryptfs.conf"
"""What gocryptfs puts in each folder it encrypts, which says so and holds its key."""


@dataclass(frozen=True)
class NewFolder:
    """A folder of a Linux host that gocryptfs is to encrypt."""

    name: str
    """The volume it is for."""
    encrypted_dir: str
    path: str
    """Where its files are to show decrypted."""
    owner: str
    """The user of nbkp, who opens it."""

    @property
    def new_dir(self) -> str:
        """Return where it is until it is done."""
        return f"{self.encrypted_dir}{NEW_FOLDER_SUFFIX}"

    @property
    def parent(self) -> str:
        """Return the folder that it is put in."""
        return str(PurePosixPath(self.encrypted_dir).parent)
