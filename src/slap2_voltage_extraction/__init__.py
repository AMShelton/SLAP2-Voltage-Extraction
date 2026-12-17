"""Old import name of :mod:`voltex`, kept so that existing scripts keep working.

``import slap2_voltage_extraction`` and ``from slap2_voltage_extraction.x
import y`` give the same objects as ``voltex`` and ``voltex.x``: every
submodule of ``voltex`` is entered in ``sys.modules`` under the old name, so
nothing is loaded twice.
"""

import importlib
import pkgutil
import sys
import warnings

import voltex
from voltex import *  # noqa: F401,F403
from voltex import __all__  # noqa: F401

warnings.warn(
    "slap2_voltage_extraction was renamed to voltex; import voltex instead.",
    DeprecationWarning,
    stacklevel=2,
)

def _alias(package: object) -> None:
    """Register the submodules of ``package`` under the old name."""
    for info in pkgutil.iter_modules(package.__path__, package.__name__ + "."):
        tail = info.name[len(voltex.__name__):]
        # Not aliased: command-line entry points, and the registration copy, which never
        # existed under the old name and would import PyTorch.
        if tail.endswith(".__main__") or tail == "._giant":
            continue
        try:
            module = importlib.import_module(info.name)
        except ImportError:  # an optional dependency of that module is missing
            continue
        sys.modules[__name__ + tail] = module
        if info.ispkg:
            _alias(module)


_alias(voltex)
del _alias
