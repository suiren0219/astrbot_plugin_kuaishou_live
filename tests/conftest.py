import importlib.util
import sys
import types
from pathlib import Path

import pytest


@pytest.fixture(scope="session")
def plugin_modules():
    root = Path(__file__).resolve().parents[1]
    package = types.ModuleType("ks_test_plugin")
    package.__path__ = [str(root)]
    sys.modules[package.__name__] = package
    result = {}
    for name in ("monitor", "kuaishou", "service"):
        spec = importlib.util.spec_from_file_location(f"ks_test_plugin.{name}", root / f"{name}.py")
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        result[name] = module
    return types.SimpleNamespace(**result)
