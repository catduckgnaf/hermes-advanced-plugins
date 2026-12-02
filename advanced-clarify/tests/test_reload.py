"""Clarify handlers stay within their registered profile and do not modify core handler order."""
import importlib.util
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "__init__.py", submodule_search_locations=[str(ROOT)])
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


class Ctx:
    profile_name = "default"

    def __init__(self):
        self.factories, self.spawned, self.toolsets = [], [], []

    def register_telegram_handler(self, f):
        self.factories.append(f)

    def register_tool(self, name, toolset, **kwargs):
        self.toolsets.append((name, toolset))

    def spawn_task(self, coro, name=None):
        coro.close()
        task = Task()
        self.spawned.append(task)
        return task

    def __getattr__(self, name):
        return lambda *a, **k: None


class Task:
    def done(self):
        return False

    def cancel(self):
        pass


class Native:
    def __init__(self):
        self.handlers = []

    def add_handler(self, h, group=0):
        self.handlers.append(h)


def install_telegram_stubs(monkeypatch):
    ext = types.ModuleType("telegram.ext")

    class Handler:
        def __init__(self, callback, pattern=None, filters=None):
            self.callback = callback
            self.pattern = pattern
            self.filters = filters

    class MessageFilter:
        def __and__(self, other):
            return self

    setattr(ext, "CallbackQueryHandler", Handler)
    setattr(ext, "MessageHandler", Handler)
    setattr(ext, "filters", types.SimpleNamespace(TEXT=MessageFilter(), REPLY=MessageFilter(),
                                                   MessageFilter=MessageFilter))
    telegram = types.ModuleType("telegram")
    setattr(telegram, "ext", ext)
    monkeypatch.setitem(sys.modules, "telegram", telegram)
    monkeypatch.setitem(sys.modules, "telegram.ext", ext)


def test_registering_another_profile_does_not_take_over_the_first_profile_client(monkeypatch):
    install_telegram_stubs(monkeypatch)
    first = load("acl_update_first")

    c1 = Ctx()
    c1.profile_name = "profile-a"
    first.register(c1)
    assert ("clarify_later", "advanced-clarify") in c1.toolsets
    native = Native()
    c1.factories[0](native, None)

    second = load("acl_update_second")
    c2 = Ctx()
    c2.profile_name = "profile-b"
    second.register(c2)

    assert second._S["app"] is None
    assert len(native.handlers) == 2
    assert not hasattr(native, "_advanced_clarify")
    assert len(c2.spawned) == 0
