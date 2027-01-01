from pathlib import Path

from iglootools_nbkp.docs.demoexample import (
    build_demo_example,
    is_current,
    render_demo_example,
)

from nbkp.config import load_config


def test_the_files_load_as_the_config_of_the_demo(tmp_path: Path) -> None:
    for name, content in render_demo_example().items():
        (tmp_path / name).write_text(content, encoding="utf-8")

    assert load_config(tmp_path) == build_demo_example().with_in_place_snapshots()


def test_only_the_content_of_the_files_makes_them_current(tmp_path: Path) -> None:
    files = {"disks.yaml": "filters: ['- excluded/']\n"}
    path = tmp_path / "disks.yaml"

    assert not is_current(tmp_path, files)
    path.write_text('# comment\nfilters:\n  - "- excluded/"\n', encoding="utf-8")
    assert is_current(tmp_path, files)
    path.write_text("filters: []\n", encoding="utf-8")
    assert not is_current(tmp_path, files)
