"""Tests for the error codes of docs/config-reference.md."""

from iglootools_nbkp.docs.validationrules import generate_rules

from nbkp.config.protocol.errors import ConfigValidationErrorKind
from nbkp.kebab import kebab


def test_lists_the_code_of_every_config_error_once() -> None:
    lines = generate_rules().splitlines()
    codes = [line.split("`")[1] for line in lines if line.startswith("| `")]
    assert sorted(codes) == sorted(map(kebab, ConfigValidationErrorKind))
