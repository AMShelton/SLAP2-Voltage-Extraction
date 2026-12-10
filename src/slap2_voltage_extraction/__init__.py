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

for _info in pkgutil.walk_packages(voltex.__path__, voltex.__name__ + "."):
    try:
        _module = importlib.import_module(_info.name)
    except ImportError:  # an optional dependency of that module is missing
        continue
    sys.modules[__name__ + _info.name[len(voltex.__name__):]] = _module
del _info, _module
