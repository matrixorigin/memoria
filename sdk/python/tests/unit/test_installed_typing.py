"""The installed SDK must advertise its inline type annotations to consumers."""

import subprocess
import sys
from importlib.resources import files
from pathlib import Path


def test_memoria_exports_pep561_marker() -> None:
    assert files("memoria").joinpath("py.typed").is_file()


def test_typed_consumer_can_parse_both_retrieval_shapes(tmp_path: Path) -> None:
    consumer = tmp_path / "consumer.py"
    consumer.write_text(
        """from memoria import RetrieveResult

rows = [{"memory_id": "m1", "content": "example"}]
plain: RetrieveResult = RetrieveResult.from_dict(rows)
explained: RetrieveResult = RetrieveResult.from_dict({"results": rows, "explain": {}})
assert plain.items == explained.items
assert plain.items[0].content == "example"
""",
        encoding="utf-8",
    )
    subprocess.run([sys.executable, str(consumer)], cwd=tmp_path, check=True)
    subprocess.run(
        [sys.executable, "-m", "mypy", "--strict", str(consumer)], cwd=tmp_path, check=True
    )
