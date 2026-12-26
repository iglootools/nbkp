"""What the tests take for granted on a host, and preflight does not look for."""

PROGRAMS = frozenset(
    {
        *("cat", "chmod", "cp", "dirname", "find", "grep", "head", "ln", "ls"),
        *("mkdir", "mv", "readlink", "rm", "sed", "sh", "sleep", "tail", "test", "tr"),
    },
)
"""The basic tools of a Unix system. A new entry is a decision not to check for it."""
