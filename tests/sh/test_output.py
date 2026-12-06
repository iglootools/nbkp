"""Tests for the messages ``nbkp sh`` prints."""

import pytest

from nbkp.sh import MountpointErrorKind, UnresolvedMountpoint
from nbkp.sh.output import format_unresolved_mountpoint


class TestFormatUnresolvedMountpoint:
    @pytest.mark.parametrize(
        ("reason", "text"),
        [
            (
                UnresolvedMountpoint(MountpointErrorKind.NOT_MOUNTED),
                "it is not mounted",
            ),
            (
                UnresolvedMountpoint(
                    MountpointErrorKind.PROBE_FAILED,
                    command="findmnt",
                    exit_code=1,
                    stderr="permission denied",
                ),
                (
                    "its mount state could not be read:"
                    " findmnt failed (exit 1): permission denied"
                ),
            ),
            (
                UnresolvedMountpoint(
                    MountpointErrorKind.TOOL_NOT_INSTALLED,
                    command="findmnt",
                ),
                "findmnt is not installed",
            ),
            (
                UnresolvedMountpoint(
                    MountpointErrorKind.UNREACHABLE,
                    error="timed out",
                ),
                "its host could not be reached: timed out",
            ),
        ],
    )
    def test_each_kind_is_worded_to_follow_because(
        self,
        reason: UnresolvedMountpoint,
        text: str,
    ) -> None:
        assert format_unresolved_mountpoint(reason) == text
