"""The old package name, slap2_voltage_extraction, stays importable."""

import importlib
import sys

import pytest

import voltex

OLD = "slap2_voltage_extraction"


def test_old_name_gives_the_same_objects():
    for name in [n for n in sys.modules if n == OLD or n.startswith(OLD + ".")]:
        del sys.modules[name]
    with pytest.warns(DeprecationWarning, match="renamed to voltex"):
        legacy = importlib.import_module(OLD)

    assert legacy.__all__ == voltex.__all__
    for name in voltex.__all__:
        assert getattr(legacy, name) is getattr(voltex, name)
    for sub in ("trace.stream", "io.load_struct_from_h5", "process_voltage"):
        assert importlib.import_module(f"{OLD}.{sub}") is importlib.import_module(f"voltex.{sub}")

    from slap2_voltage_extraction.trace import TraceStream

    assert TraceStream is voltex.trace.TraceStream
