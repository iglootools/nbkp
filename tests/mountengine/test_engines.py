"""What must hold for every mount engine, a new one included."""

from pathlib import Path
from typing import get_args

import pytest

from nbkp.config import MountEngineName

_ROOT = Path(__file__).parents[2]


@pytest.mark.parametrize("engine", get_args(MountEngineName.__value__))
@pytest.mark.parametrize(
    "document",
    ["docs/domain.md", "docs/features.md", "docs/usage.md", "docs/internals.md"],
)
def test_an_engine_is_documented_where_users_choose_one(
    document: str,
    engine: MountEngineName,
) -> None:
    text = (_ROOT / document).read_text(encoding="utf-8")
    assert f"`{engine}`" in text or f"engine: {engine}" in text
