"""What the tests take for granted on a host, and preflight does not look for."""

PROGRAMS = frozenset(
    {
        *("awk", "base64", "cat", "chmod", "cp", "dirname", "find", "grep", "head"),
        *(
            "ln",
            "ls",
            "mkdir",
            "mkfifo",
            "mktemp",
            "mv",
            "readlink",
            "rm",
            "sed",
            "sh",
            "sleep",
            "sort",
            "tail",
            "test",
            "tr",
            "uniq",
        ),
    },
)
"""The basic tools of a Unix system. A new entry is a decision not to check for it."""
