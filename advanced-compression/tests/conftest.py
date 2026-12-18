"""Fixtures: the plugin loaded as package ``advanced_compression`` (its directory name has a dash), real
Hermes core on sys.path when present (HERMES_AGENT_REPO, default ~/.hermes/hermes-agent) for the engine
tests, and a synthetic compaction request in the exact shape core's lean tail_mode sends."""
from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path

import pytest

CORE = Path(os.environ.get("HERMES_AGENT_REPO", "~/.hermes/hermes-agent")).expanduser()
if CORE.is_dir() and str(CORE) not in sys.path:
    sys.path.insert(0, str(CORE))
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))  # tests/support.py (importlib mode has no rootdir imports)
sys.path[:] = [p for p in sys.path if Path(p or ".").resolve() != ROOT]


class _RootIsNotATestPackage:
    @pytest.hookimpl(tryfirst=True)
    def pytest_collect_directory(self, path, parent):
        return pytest.Dir.from_parent(parent, path=path) if Path(path).resolve() == ROOT else None


def pytest_configure(config):
    if not config.pluginmanager.has_plugin("advanced-compression-root"):
        config.pluginmanager.register(_RootIsNotATestPackage(), "advanced-compression-root")


def _load_package():
    if "advanced_compression" in sys.modules:
        return sys.modules["advanced_compression"]
    spec = importlib.util.spec_from_file_location("advanced_compression", ROOT / "__init__.py",
                                                  submodule_search_locations=[str(ROOT)])
    mod = importlib.util.module_from_spec(spec)
    sys.modules["advanced_compression"] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="session")
def ac():
    pkg = _load_package()
    import advanced_compression.evidence
    import advanced_compression.hybrid
    import advanced_compression.notices
    import advanced_compression.pipeline
    import advanced_compression.request
    import advanced_compression.rules
    import advanced_compression.validate  # noqa: F401
    return pkg


from support import typed_request  # noqa: E402


@pytest.fixture
def request_messages():
    return typed_request()
