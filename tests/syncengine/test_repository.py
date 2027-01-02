"""Tests for what the engines that back up to a repository have in common."""

from nbkp.syncengine.repository import identify_repository
from nbkp.syncengine.service import ServiceState

_ID = "90af9a3fe7" + "b" * 54
_REPOSITORY_CONFIG = f"""{{
  "version": 2,
  "id": "{_ID}",
  "chunker_polynomial": "25b468838dcb75"
}}"""


def test_a_repository_that_opens_says_its_id() -> None:
    answer = identify_repository(_REPOSITORY_CONFIG)
    assert answer.state is ServiceState.READY
    assert answer.repository_id == _ID


def test_an_answer_without_an_id_is_a_refusal() -> None:
    assert identify_repository("").state is ServiceState.REFUSED
