"""An encrypted folder to create, and what tells that there is one."""

import re
from dataclasses import dataclass
from pathlib import PurePosixPath

GOCRYPTFS = "gocryptfs"

GOCRYPTFS_CONFIG_FILE = "gocryptfs.conf"
"""What gocryptfs puts in each folder it encrypts, which says so and holds its key."""

FSCRYPT = "fscrypt"

FSCRYPT_CONF = "/etc/fscrypt.conf"
"""The settings of fscrypt, which its setup writes. It does nothing without them."""

FSCRYPT_KERNEL_FEATURE = "/sys/fs/ext4/features/encryption"
"""There when the kernel can encrypt folders of ext4. That of WSL2 cannot."""

NOT_ENCRYPTED = re.compile(r"is\s+not\s+(encrypted|setup\s+for\s+use)")
"""What fscrypt prints about a folder that is an ordinary one. It wraps its lines."""

FSCRYPT_FILESYSTEM = "ext4"
"""Where nbkp creates folders for fscrypt."""

NEW_FOLDER_SUFFIX = ".nbkp-new"
"""What the name of an encrypted folder ends with until all of it is there."""


@dataclass(frozen=True)
class NewFolder:
    """A folder of a Linux host to encrypt."""

    name: str
    """The volume it is for."""
    encrypted_dir: str
    path: str
    """Where its files are to show decrypted."""
    owner: str
    """The user of nbkp, who opens it."""
    tool: str = GOCRYPTFS
    """The program that encrypts it."""

    @property
    def new_dir(self) -> str:
        """Return where gocryptfs has it until it is done."""
        return f"{self.encrypted_dir}{NEW_FOLDER_SUFFIX}"

    @property
    def parent(self) -> str:
        """Return the folder that it is put in."""
        return str(PurePosixPath(self.encrypted_dir).parent)
