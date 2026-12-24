"""Running a shell script that ships with nbkp on a volume's host, without a copy."""

from importlib.resources import files

# Stands for a newline: csh, when it is the host's login shell, refuses one inside
# quotes. fish, as a login shell, changes a doubled backslash and one before a single
# quote even inside single quotes. So a script holds none of the three.
_NEWLINE = "~"
NOT_IN_A_SCRIPT = (_NEWLINE, "\\\\", "\\'")
"""What a script must not contain to arrive as it was written."""

_RUN_SCRIPT = (
    f'script=$(printf "%s" "$1" | tr "{_NEWLINE}" "\\n"); shift; eval "$script"'
)


def script_command(package: str, name: str, *args: str) -> list[str]:
    """
    Return the argument list that runs the script *name* of *package* with *args*.

    The script travels as an argument: a host needs nothing of nbkp's, and standard
    input stays free.
    """
    script = files(package).joinpath(name).read_text(encoding="utf-8")
    return ["sh", "-c", _RUN_SCRIPT, "sh", script.replace("\n", _NEWLINE), *args]
