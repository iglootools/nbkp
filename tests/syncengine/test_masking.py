"""Tests for the masking of secrets in output that comes in chunks."""

import pytest

from nbkp.syncengine.masking import SecretMask


def _masked(secrets: list[str], *chunks: str) -> str:
    mask = SecretMask(secrets)
    return "".join([*(mask.feed(chunk) for chunk in chunks), mask.flush()])


@pytest.mark.parametrize(
    ("secrets", "text", "expected"),
    [
        (["s3cret"], "a s3cret, twice s3cret.", "a ***, twice ***."),
        (["s3cret"], "s3cre and s3", "s3cre and s3"),
        (["abab"], "xababab", "x***ab"),
        # The longer one wins, or its end would be shown.
        (["abc", "abcdef"], "abcdef abc abcd", "*** *** ***d"),
        (["a.b"], "a.b axb", "*** axb"),
        (["two\nlines"], "two\nlines two", "*** two"),
        ([""], "nothing", "nothing"),
        ([], "nothing", "nothing"),
    ],
)
def test_it_masks_the_same_however_the_text_is_cut(
    secrets: list[str],
    text: str,
    expected: str,
) -> None:
    assert _masked(secrets, text) == expected
    assert _masked(secrets, *text) == expected
    for cut in range(len(text)):
        assert _masked(secrets, text[:cut], text[cut:]) == expected


def test_text_that_cannot_be_a_secret_is_not_held_back() -> None:
    assert SecretMask(["s3cret"]).feed("50% done") == "50% done"
