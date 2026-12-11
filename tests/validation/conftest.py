"""Make ``validation.py`` importable without Home Assistant.

The integration package's ``__init__`` imports Home Assistant. These tests
cover only the pure validation module, so when Home Assistant is not
installed the package is replaced by an empty namespace before the module is
imported. With Home Assistant installed the real package is used.
"""

from __future__ import annotations

import importlib
from pathlib import Path
import sys
import types

ROOT = Path(__file__).resolve().parents[2]
PACKAGE = "custom_components.goodwe_modbus"

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    importlib.import_module(f"{PACKAGE}.validation")
except ImportError:
    for name, path in (
        ("custom_components", ROOT / "custom_components"),
        (PACKAGE, ROOT / "custom_components" / "goodwe_modbus"),
    ):
        module = types.ModuleType(name)
        module.__path__ = [str(path)]
        sys.modules[name] = module
    importlib.import_module(f"{PACKAGE}.validation")
