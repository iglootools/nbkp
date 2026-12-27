"""
Read a state again until it shows what was changed.

udev, udisks and macOS report their state apart from the commands that change it, and do
not document that a change shows by the time its command returns.
See "Retries" in docs/internals.md.
"""

from collections.abc import Callable
from typing import cast

from tenacity import RetryCallState, Retrying, retry_if_result, wait_fixed


def read_until[T](
    read: Callable[[], T],
    expected: Callable[[T], bool],
    *,
    attempts: int,
    delay_s: float,
    sleep: Callable[[float], None],
    before_again: Callable[[], None] = lambda: None,
    in_a_row: int = 1,
) -> T:
    """
    Read until the state is the *expected* one, and return the last one read.

    It is not the expected one when *attempts* ran out. What *read* raises is raised.

    That something is gone can also mean that it is not listed yet: ask for the expected
    state several times *in_a_row* then. When the attempts run out in the middle of a
    row, reading goes on until the row is complete or broken.
    """
    seen = 0

    def is_unproven(state: T) -> bool:
        nonlocal seen
        seen = seen + 1 if expected(state) else 0
        return seen < in_a_row

    return Retrying(
        stop=lambda state: state.attempt_number >= attempts and seen == 0,
        wait=wait_fixed(delay_s),
        retry=retry_if_result(is_unproven),
        before_sleep=lambda _: before_again(),
        retry_error_callback=_last_reading,
        sleep=sleep,
    )(read)


def _last_reading[T](state: RetryCallState) -> T:
    assert state.outcome is not None  # noqa: S101 -- set once a reading was made
    return cast("T", state.outcome.result())
