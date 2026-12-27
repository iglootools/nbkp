"""
The host engine of WSL2, the Linux that runs in Windows.

WSL2 mounts the drives of Windows itself, by default without the ``metadata`` option,
which keeps the permissions of files.
"""

from nbkp.hostengine.engine import HostEngine

# The kernel's own view of the mount, rather than /etc/wsl.conf: that file only applies
# once WSL restarts, and does not tell how a drive was mounted by hand. drvfs is WSL's
# name for a Windows drive, and its options are separated by semicolons:
#   9p rw,noatime,aname=drvfs;path=C:\;uid=1000;gid=1000;metadata;symlinkroot=/mnt/,...
# Anything else is not recognized, such as a drive shared through virtiofs.
_KEEPS_NO_PERMISSIONS = (
    "mount=$(findmnt --noheadings --raw --output FSTYPE,OPTIONS"
    ' --target "$1" 2>/dev/null)'
    ' && case "$mount" in'
    ' *";metadata;"*|*";metadata,"*|*";metadata") false;;'
    ' "9p "*"aname=drvfs;"*) true;;'
    " *) false;;"
    " esac"
)

WSL = HostEngine(
    kernel_release="*[Mm]icrosoft*",
    keeps_no_permissions=_KEEPS_NO_PERMISSIONS,
)
