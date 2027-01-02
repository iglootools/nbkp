"""Tests for whether two lists of filter rules let the same file through."""

import pytest

from nbkp.syncengine.rclone.filters import (
    FilterRules,
    UnreadableFiltersError,
    find_common_file,
)

type _Rules = tuple[str, ...]


def _find(
    first: _Rules,
    second: _Rules,
    *,
    ignores_case: bool = False,
) -> tuple[str, str] | None:
    return find_common_file(
        FilterRules(first, ignores_case),
        FilterRules(second, ignores_case),
    )


_PHOTOS = (
    "- .*",
    "- .*/**",
    "- /*/*/*-{img,jpg,vid}/**",
    "+ /{2023,2024}/*/**",
    "- **",
)
_METADATA = ("- /*/*/.meta/{cache,tmp}/**", "+ /{2023,2024}/*/.meta/**", "- **")


@pytest.mark.parametrize(
    ("first", "second"),
    [
        (_PHOTOS, _METADATA),
        (("- *.1",), ("+ *.1", "- *")),
        (("- /1/",), ("+ /1/**", "- *")),
        (("+ /a/**", "- **"), ("+ /b/**", "- **")),
        # One star stays in its folder.
        (("+ /*", "- **"), ("- /*",)),
        (("+ /[a-c]", "- **"), ("+ /[d-f]", "- **")),
        (("+ /a?", "- **"), ("+ /a", "- **")),
        (("+ /{a,b{c,d}}", "- **"), ("+ /{b,c,d}", "- **")),
        (("+ \\*", "- **"), ("+ a", "- **")),
        # The first rule that matches wins.
        (("- /a", "+ /a", "- **"), ("+ /a", "- **")),
        # A rule for a folder lets none of its files through.
        (("+ /a/", "- **"), ()),
        (("- **",), ()),
        # No file has such a name.
        (("+ /a//b", "+ /./c", "+ /d/../e", "- **"), ()),
    ],
)
def test_filters_that_never_meet_are_told(first: _Rules, second: _Rules) -> None:
    assert _find(first, second) is None
    assert _find(second, first) is None


@pytest.mark.parametrize(
    ("first", "second", "path"),
    [
        ((), (), "a"),
        (("- *.jpg",), ("+ *.jp*", "- *"), ".jp"),
        (("+ /2024/**", "- **"), ("+ *.raw", "- *"), "2024/.raw"),
        # Without a slash in front, a pattern starts in any folder.
        (("+ b/c", "- *"), ("+ /a/**", "- **"), "a/b/c"),
        (("+ /x/{a,b}", "- **"), ("+ /x/{b,c}", "- **"), "x/b"),
        (_PHOTOS[3:], _METADATA, "2023/a/.meta/a"),
    ],
)
def test_filters_that_meet_come_with_an_example(
    first: _Rules,
    second: _Rules,
    path: str,
) -> None:
    assert _find(first, second) == (path, path)


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("/a", "/A"),
        ("/\u00e9", "/\u00c9"),
        ("/\u00e9", "/e\u0301"),
        # Whichever letter it is, it is one character or two.
        ("/?", "/n?"),
    ],
)
def test_names_that_some_storage_takes_for_the_same_meet(
    first: str,
    second: str,
) -> None:
    found = _find((f"+ {first}", "- **"), (f"+ {second}", "- **"))
    assert found is not None
    assert found[0] != found[1]


def test_files_split_by_extension_need_filters_that_ignore_case() -> None:
    """``a.JPG`` would be the file of one sync, and ``a.jpg`` that of the other."""
    photos, others = ("+ *.jpg", "- *"), ("- *.jpg",)
    assert _find(photos, others) is not None
    assert _find(photos, others, ignores_case=True) is None


@pytest.mark.parametrize(
    "rule",
    [
        *("- {{a.*}}", "- \\{{a", "- a***", "- {a", "- a}", "- a]", "- \\d"),
        # Versions of rclone disagree on whether it takes a slash.
        *("- [!a]", "- [^a]"),
        *("- [c-a]", "- [\u00e0-\u00e9]", "- [[:alpha:]]"),
    ],
)
def test_a_rule_that_nbkp_does_not_read_proves_nothing(rule: str) -> None:
    with pytest.raises(UnreadableFiltersError) as caught:
        _find((rule,), ("- **",))
    assert caught.value.rule == rule


def test_filters_that_would_take_too_long_are_given_up() -> None:
    ends = "".join("?" for _ in range(14))
    with pytest.raises(UnreadableFiltersError) as caught:
        _find((f"+ /**a{ends}b", "- **"), (f"+ /**c{ends}d", "- **"))
    assert caught.value.rule == ""


def test_each_path_is_of_the_filters_at_its_place() -> None:
    upper, lower = ("+ /A", "- **"), ("+ /a", "- **")
    assert _find(upper, lower) == ("A", "a")
    assert _find(lower, upper) == ("a", "A")
