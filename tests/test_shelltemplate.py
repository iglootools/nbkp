"""Tests for :mod:`nbkp.shelltemplate`."""

import pytest
from jinja2 import UndefinedError

from nbkp.shelltemplate import comment_out, render


def test_a_missing_value_is_an_error() -> None:
    with pytest.raises(UndefinedError):
        render("nbkp.sh", "backup.sh.j2")


def test_comment_out_leaves_blank_lines_alone() -> None:
    assert comment_out("a\n\n  b\n") == "# a\n\n#   b\n"
