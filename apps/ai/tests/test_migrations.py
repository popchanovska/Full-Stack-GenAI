from pathlib import Path

import pytest

from triagebot_ai.migrations import MigrationError, checksum, discover


def test_discover_orders_by_filename(tmp_path: Path) -> None:
    for name in ("0010_later.sql", "0002_second.sql", "0001_first.sql"):
        (tmp_path / name).write_text("SELECT 1;", encoding="utf-8")
    (tmp_path / "notes.md").write_text("not a migration", encoding="utf-8")

    assert [path.name for path in discover(tmp_path)] == [
        "0001_first.sql",
        "0002_second.sql",
        "0010_later.sql",
    ]


def test_discover_rejects_a_missing_directory(tmp_path: Path) -> None:
    with pytest.raises(MigrationError):
        discover(tmp_path / "does-not-exist")


def test_checksum_detects_an_edit() -> None:
    assert checksum("SELECT 1;") == checksum("SELECT 1;")
    assert checksum("SELECT 1;") != checksum("SELECT 2;")
