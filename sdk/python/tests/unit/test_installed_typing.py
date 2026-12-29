"""The installed SDK must advertise its inline type annotations to consumers."""

from importlib.resources import files


def test_memoria_exports_pep561_marker() -> None:
    assert files("memoria").joinpath("py.typed").is_file()
