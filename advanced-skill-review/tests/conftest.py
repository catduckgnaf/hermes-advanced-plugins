"""Fixtures: a throwaway Hermes root with one named profile, real core code on sys.path
(HERMES_AGENT_REPO, default ~/.hermes/hermes-agent), and the plugin loaded with a fake context."""
from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path

import pytest

CORE = Path(os.environ.get("HERMES_AGENT_REPO", "~/.hermes/hermes-agent")).expanduser()
if str(CORE) not in sys.path:
    sys.path.insert(0, str(CORE))
PLUGIN_DIR = Path(__file__).resolve().parents[1]
CONFIG = "skills:\n  write_approval: true\n"
# Running from the plugin root puts it on sys.path, where store.py could shadow a core module.
sys.path[:] = [p for p in sys.path if Path(p or ".").resolve() != PLUGIN_DIR]


class _RootIsNotATestPackage:
    """The plugin root has an __init__.py with relative imports; collect it as a plain directory so
    pytest does not import it standalone. Registered globally: the root's collector is created by its
    parent's hook proxy, which never sees a conftest inside the root."""

    @pytest.hookimpl(tryfirst=True)
    def pytest_collect_directory(self, path, parent):
        return pytest.Dir.from_parent(parent, path=path) if Path(path).resolve() == PLUGIN_DIR else None


def pytest_configure(config):
    if not config.pluginmanager.has_plugin("asr-root"):
        config.pluginmanager.register(_RootIsNotATestPackage(), "asr-root")


class FakeCtx:
    def __init__(self, settings):
        self.settings, self.tools, self.hooks, self.commands = settings, {}, {}, {}

    def get_config(self, key, default=None):
        return self.settings.get(key, default)

    def register_tool(self, name, toolset, schema, handler, **_):
        self.tools[name] = (toolset, schema, handler)

    def register_hook(self, name, cb, **_):
        self.hooks[name] = cb

    def register_command(self, name, handler, **_):
        self.commands[name] = handler

    def ask_choice(self, question, choices):
        from hermes_cli.plugin_choices import ask_choice
        return ask_choice(question, choices)


@pytest.fixture
def hermes(tmp_path, monkeypatch):
    root = tmp_path / ".hermes"
    prof = root / "profiles" / "coding"
    for home in (root, prof):
        home.mkdir(parents=True)
        (home / "config.yaml").write_text(CONFIG)
    for var in ("HERMES_KANBAN_DB", "HERMES_KANBAN_BOARD", "HERMES_KANBAN_HOME", "HERMES_KANBAN_TASK",
                "HERMES_CRON_SESSION"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("HERMES_HOME", str(root))
    monkeypatch.setenv("HOME", str(tmp_path))
    return root, prof


@pytest.fixture
def plugin(hermes):
    spec = importlib.util.spec_from_file_location(
        f"asr_{id(hermes)}", PLUGIN_DIR / "__init__.py", submodule_search_locations=[str(PLUGIN_DIR)])
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    # Batches open at once and without a daily budget unless a test asks for the defaults (test_daily_digest).
    ctx = FakeCtx({"apply_script": "", "explain_wait_minutes": 10, "batch_open_hour": -1, "max_batches_per_day": 0})
    ctx.profile_name = "coding"
    mod.register(ctx)
    mod.ctx = ctx
    mod._spawn_apply = lambda fn: fn()  # background approvals run inline in tests
    yield mod
    sys.modules.pop(spec.name, None)
