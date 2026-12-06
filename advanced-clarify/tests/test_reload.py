"""Clarify handlers stay within their registered profile and do not modify core handler order."""
import asyncio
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
        self.factories, self.spawned, self.toolsets, self.hooks = [], [], [], {}

    def register_telegram_handler(self, f):
        self.factories.append(f)

    def register_tool(self, name, toolset, **kwargs):
        self.toolsets.append((name, toolset))

    def register_hook(self, name, callback):
        self.hooks[name] = callback

    def spawn_task(self, coro, name=None):
        coro.close()
        task = Task()
        self.spawned.append(task)
        return task

    def __getattr__(self, name):
        return lambda *a, **k: None


class Task:
    finished = False

    def done(self):
        return self.finished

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
    c2.hooks["on_kanban_dispatch_tick"](board="default")  # profile-b never connected: nothing to restart
    assert len(c2.spawned) == 0


def test_reload_of_the_same_profile_restarts_the_delivery_loop(monkeypatch):
    install_telegram_stubs(monkeypatch)
    monkeypatch.delitem(sys.modules, "_advanced_clarify_runtime", raising=False)
    loop = asyncio.new_event_loop()
    try:
        first, c1, native = load("acl_reload_first"), Ctx(), Native()
        c1.profile_name = "profile-r"
        first.register(c1)

        async def connect():
            c1.factories[0](native, None)
        loop.run_until_complete(connect())
        assert len(c1.spawned) == 1

        second, c2 = load("acl_reload_second"), Ctx()
        c2.profile_name = "profile-r"
        second.register(c2)
        assert second._S["app"] is native  # adopted without the factory running again

        async def tick():
            c2.hooks["on_kanban_dispatch_tick"](board="default")
        loop.run_until_complete(tick())
        assert len(c2.spawned) == 0  # the old loop's cancellation has not finished: no second loop
        c1.spawned[0].finished = True  # now it has
        loop.run_until_complete(tick())
        assert len(c2.spawned) == 1  # restarted once
        loop.run_until_complete(tick())
        assert len(c2.spawned) == 1  # and not again while it runs
        assert len(native.handlers) == 2  # handlers were not added twice
    finally:
        loop.close()
