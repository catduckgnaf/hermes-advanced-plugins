"""Load the plugin directory as the package ``advanced_clarify`` (Hermes imports it as a package, so the
relative ``from . import core`` resolves), and stop pytest from importing the root ``__init__.py`` as a
test package of its own."""
import importlib.util
import sys
from pathlib import Path

import pytest

PACKAGE = "advanced_clarify"
ROOT = Path(__file__).resolve().parents[1]
sys.path[:] = [p for p in sys.path if Path(p or ".").resolve() != ROOT]

if PACKAGE not in sys.modules:
    _spec = importlib.util.spec_from_file_location(PACKAGE, ROOT / "__init__.py", submodule_search_locations=[str(ROOT)])
    _mod = importlib.util.module_from_spec(_spec)
    sys.modules[PACKAGE] = _mod
    _spec.loader.exec_module(_mod)


class _RootIsNotATestPackage:
    @pytest.hookimpl(tryfirst=True)
    def pytest_collect_directory(self, path, parent):
        return pytest.Dir.from_parent(parent, path=path) if Path(path).resolve() == ROOT else None


def pytest_configure(config):
    if not config.pluginmanager.has_plugin("advanced-clarify-root"):
        config.pluginmanager.register(_RootIsNotATestPackage(), "advanced-clarify-root")
