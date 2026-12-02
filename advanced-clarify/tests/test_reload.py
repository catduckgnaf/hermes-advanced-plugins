"""A plugin update or reload must re-wire the Telegram handler and restart delivery (core wires each
(plugin, factory qualname) once per client, so each load needs its own qualname)."""
import importlib.util
import sys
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
        self.factories, self.spawned = [], []

    def register_telegram_handler(self, f):
        self.factories.append(f)

    def spawn_task(self, coro, name=None):
        coro.close()
        task = Task()
        self.spawned.append(task)
        return task

    def __getattr__(self, name):  # every other register_* is a no-op here
        return lambda *a, **k: None


class Task:
    def __init__(self):
        self.cancelled = False

    def done(self):
        return self.cancelled

    def cancel(self):
        self.cancelled = True


class Native:
    def __init__(self):
        self.handlers = []

    def add_handler(self, h, group=0):
        self.handlers.append(h)

    def remove_handler(self, h, group=0):
        self.handlers.remove(h)


def test_reload_rewires_and_retires_the_old_copy():
    old, new = load("acl_reload_old"), load("acl_reload_new")
    c1, c2 = Ctx(), Ctx()
    old.register(c1)
    new.register(c2)
    f1, f2 = c1.factories[0], c2.factories[0]
    assert f1.__qualname__ != f2.__qualname__  # core keys wiring by qualname: the new copy gets wired
    native = Native()
    f1(native, None)
    assert len(native.handlers) == 2 and len(c1.spawned) == 1
    f2(native, None)  # what core's rewire does after the update
    assert native.handlers == native._advanced_clarify["handlers"]
    assert c1.spawned[0].cancelled and len(c2.spawned) == 1 and not c2.spawned[0].cancelled
    assert new._S["app"] is native


class RunningLoop:
    """Stands in for the gateway's event loop: runs scheduled callbacks at once."""

    def is_running(self):
        return True

    def call_soon_threadsafe(self, fn, *args):
        fn(*args)


def install_telegram_stubs(monkeypatch):
    import types

    ext = types.ModuleType("telegram.ext")

    class Handler:
        def __init__(self, callback, pattern=None, filters=None):
            self.callback = callback
            self.pattern = pattern
            self.filters = filters

    class MessageFilter:
        def __and__(self, other):
            return self

    ext.CallbackQueryHandler = Handler
    ext.MessageHandler = Handler
    ext.filters = types.SimpleNamespace(TEXT=MessageFilter(), REPLY=MessageFilter(), MessageFilter=MessageFilter)
    telegram = types.ModuleType("telegram")
    telegram.ext = ext
    monkeypatch.setitem(sys.modules, "telegram", telegram)
    monkeypatch.setitem(sys.modules, "telegram.ext", ext)


def test_registering_another_profile_does_not_take_over_the_first_profile_client(monkeypatch):
    install_telegram_stubs(monkeypatch)
    first = load("acl_update_first")

    c1 = Ctx()
    c1.profile_name = "profile-a"
    first.register(c1)
    native = Native()
    c1.factories[0](native, None)
    first._RT["loop"] = RunningLoop()

    second = load("acl_update_second")
    c2 = Ctx()
    c2.profile_name = "profile-b"
    second.register(c2)

    assert second._S["app"] is None
    assert len(native.handlers) == 2
    assert len(c2.spawned) == 0

