"""Tests for nbkp.cliwiring.choices: enum values typed in kebab-case."""

import pytest

from nbkp.cli import app
from nbkp.cliwiring.choices import UnknownChoiceError, kebab_choice
from nbkp.policy import Strictness
from tests.fixtures.cli import runner


class TestKebabChoice:
    def test_each_choice_parses_to_its_member(self) -> None:
        parse = kebab_choice(Strictness)["parser"]
        assert parse("ignore-inactive") is Strictness.IGNORE_INACTIVE
        assert parse("ignore-none") is Strictness.IGNORE_NONE

    def test_a_default_member_is_kept(self) -> None:
        parse = kebab_choice(Strictness)["parser"]
        assert parse(Strictness.IGNORE_NONE) is Strictness.IGNORE_NONE

    def test_the_snake_case_value_is_refused_with_the_choices(self) -> None:
        with pytest.raises(UnknownChoiceError) as raised:
            kebab_choice(Strictness)["parser"]("ignore_none")
        assert raised.value.choices == ["ignore-none", "ignore-inactive"]

    def test_help_and_completion_offer_kebab_case(self) -> None:
        choice = kebab_choice(Strictness)
        assert choice["metavar"] == "<ignore-none|ignore-inactive>"
        assert choice["autocompletion"]("ignore-n") == ["ignore-none"]

    def test_an_unknown_choice_is_a_usage_error(self) -> None:
        result = runner.invoke(app, ["preflight", "check", "-S", "ignore_none"])
        assert result.exit_code == 2
        assert "'ignore_none'" in result.output
