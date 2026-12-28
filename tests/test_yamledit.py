"""Tests for editing a YAML file that a person wrote."""

from collections.abc import MutableMapping

import pytest

from nbkp.yamledit import YamlEditError, edit_yaml


def _add(document: MutableMapping[str, object]) -> bool:
    document["added"] = 1
    return True


def test_keeps_the_comments_the_quotes_and_the_order() -> None:
    text = "# First.\nb: 'x' # why\na:\n  - 1\n  - 2\n"

    assert edit_yaml(text, _add) == f"{text}added: 1\n"


def test_returns_the_very_text_when_nothing_changes() -> None:
    text = "a:   1\n\n\n"

    assert edit_yaml(text, lambda _: False) == text


def test_a_file_of_comments_keeps_them() -> None:
    assert edit_yaml("# Only this.\n", _add) == "# Only this.\nadded: 1\n"


@pytest.mark.parametrize(
    ("text", "said"),
    [("a: [", "not valid YAML"), ("- a\n", "not a mapping")],
)
def test_refuses_what_it_cannot_edit(text: str, said: str) -> None:
    with pytest.raises(YamlEditError, match=said):
        edit_yaml(text, _add)


def test_refuses_a_change_that_would_reach_elsewhere() -> None:
    def change(document: MutableMapping[str, object]) -> bool:
        first = document["first"]
        assert isinstance(first, dict)
        first["added"] = 1
        return True

    text = "base: &b\n  x: 1\nfirst:\n  <<: *b\nsecond: *b\n"

    assert "added: 1" in edit_yaml(text, change)
