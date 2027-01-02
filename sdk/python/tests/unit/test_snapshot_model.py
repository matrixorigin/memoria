"""Decode snapshot rows through the SDK's public model."""

import pytest

from memoria import MemoriaResponseError, Snapshot


@pytest.mark.parametrize("row", [{}, {"name": None}, {"name": 42}, {"name": ""}, {"name": " \t"}])
def test_snapshot_requires_a_name(row):
    with pytest.raises(MemoriaResponseError, match="name"):
        Snapshot.from_dict(row)


def test_snapshot_preserves_display_name():
    snapshot = Snapshot.from_dict({"name": "  月度汇总 📊  ", "memory_count": 0})
    assert snapshot.name == "  月度汇总 📊  "
    assert snapshot.memory_count == 0
