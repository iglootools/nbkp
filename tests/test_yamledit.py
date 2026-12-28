"""Tests for editing a YAML file that a person wrote."""

from collections.abc import MutableMapping

import pytest

from nbkp.yamledit import YamlEditError, add_entry, edit_yaml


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


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("", "s:\n  new:\n    k: v\n"),
        ("a: 1\n", "a: 1\n\ns:\n  new:\n    k: v\n"),
        ("s:\n", "s:\n  new:\n    k: v\n"),
        ("s: # none\na: 1", "s: # none\n  new:\n    k: v\na: 1\n"),
        (
            "s:\n    old:\n        a: [1,\n          2]  # y\n\n# Next.\nt: 1\n",
            (
                "s:\n    old:\n        a: [1,\n          2]  # y\n\n"
                "    new:\n      k: v\n\n# Next.\nt: 1\n"
            ),
        ),
    ],
)
def test_adds_an_entry_after_the_last_one(text: str, expected: str) -> None:
    assert add_entry(text, "s", "new", {"k": "v"}) == expected


@pytest.mark.parametrize(
    ("text", "said"),
    [
        ("s: {}\n", "cannot|not written"),
        ("s: {a: 1}\n", "not written"),
        ("s:\n  new: 1\n", "already"),
        ("- s\n", "not a mapping"),
        ("s: [\n", "not valid YAML"),
    ],
)
def test_refuses_to_add_where_it_cannot(text: str, said: str) -> None:
    with pytest.raises(YamlEditError, match=said):
        add_entry(text, "s", "new", {"k": "v"})
