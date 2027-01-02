"""Tests for what the engines that back up to a repository have in common."""

import pytest

from nbkp.syncengine.repository import identify_repository
from nbkp.syncengine.service import RefusalKind, ServiceState

_ID = "90af9a3fe7" + "b" * 54
_REPOSITORY_CONFIG = f"""{{
  "version": 2,
  "id": "{_ID}",
  "chunker_polynomial": "25b468838dcb75"
}}"""


@pytest.mark.parametrize("written", [_ID, _ID[:10]])
def test_the_id_may_be_the_short_one_that_init_prints(written: str) -> None:
    answer = identify_repository(_REPOSITORY_CONFIG, written)
    assert answer.state is ServiceState.READY


@pytest.mark.parametrize(
    ("written", "refusal"),
    [
        (None, RefusalKind.REPOSITORY_ID_NOT_WRITTEN),
        ("b" * 10, RefusalKind.ANOTHER_REPOSITORY),
    ],
)
def test_a_repository_without_its_id_in_the_config_is_not_confirmed(
    written: str | None,
    refusal: RefusalKind,
) -> None:
    answer = identify_repository(_REPOSITORY_CONFIG, written)
    assert answer.state is ServiceState.REPOSITORY_NOT_CONFIRMED
    assert answer.refusal is refusal
    assert answer.detail == _ID


def test_an_answer_without_an_id_confirms_nothing() -> None:
    assert identify_repository("", _ID).state is ServiceState.REFUSED
