"""The guard that keeps a test run from truncating a real database."""

from __future__ import annotations

import pytest

from conftest import require_test_database  # noqa: E402 (pytest puts tests/ on sys.path)


@pytest.mark.parametrize(
    "url",
    [
        "postgresql://u:p@localhost:5433/triagebot_test",
        "postgresql://u:p@host/triagebot_test",
    ],
)
def test_accepts_a_test_database(url: str) -> None:
    assert require_test_database(url).endswith("_test")


@pytest.mark.parametrize(
    "url",
    [
        "postgresql://u:p@localhost:5433/triagebot",
        "postgresql://u:p@localhost:5432/resumedb",
        "postgresql://u:p@localhost/postgres",
    ],
)
def test_refuses_anything_else(url: str) -> None:
    with pytest.raises(RuntimeError, match="TRUNCATE"):
        require_test_database(url)


def test_the_message_names_the_database_it_refused() -> None:
    with pytest.raises(RuntimeError, match="triagebot"):
        require_test_database("postgresql://u:p@localhost:5433/triagebot")
