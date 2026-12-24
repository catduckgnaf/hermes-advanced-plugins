"""Compatibility gate and fail-open registration, without starting Hermes."""
import builtins
import logging
import sys
import types

import pytest


class Compatible:
    def _call_summary_llm(self, messages, prompt_started_at, data_use=None):
        pass

    def should_compress_info(self, prompt_tokens=None):
        pass

    def update_model(self, **kwargs):
        pass


class Changed(Compatible):
    def _call_summary_llm(self, messages, new_argument):
        pass


class Context:
    def __init__(self):
        self.engines = []
        self.commands = []
        self.tools = []

    def register_auxiliary_task(self, *args, **kwargs):
        pass

    def register_context_engine(self, engine):
        self.engines.append(engine)

    def register_command(self, name, handler, **kwargs):
        self.commands.append((name, handler))

    def register_tool(self, **kwargs):
        self.tools.append(kwargs)


def fake_core(monkeypatch, cls):
    agent = types.ModuleType("agent")
    agent.__path__ = []
    core = types.ModuleType("agent.context_compressor")
    core.ContextCompressor = cls
    monkeypatch.setitem(sys.modules, "agent", agent)
    monkeypatch.setitem(sys.modules, "agent.context_compressor", core)


def test_shape_gate_accepts_compatible_and_rejects_changed(ac, monkeypatch):
    fake_core(monkeypatch, Compatible)
    assert ac.core_shape_problems() == []
    fake_core(monkeypatch, Changed)
    assert "signature" in " ".join(ac.core_shape_problems())
    fake_core(monkeypatch, type("Missing", (), {}))
    assert "update_model" in " ".join(ac.core_shape_problems())


def test_changed_shape_keeps_surfaces_and_posts_once(ac, monkeypatch, caplog):
    fake_core(monkeypatch, Changed)
    monkeypatch.setattr(ac.log, "_advanced_compression_warned", False, raising=False)
    monkeypatch.setattr(ac, "_compatibility_problem", None)
    posts = []
    monkeypatch.setattr(ac.notices, "post", lambda *args, **kwargs: posts.append(args))
    ctx = Context()
    with caplog.at_level(logging.WARNING, logger="advanced-compression"):
        ac.register(ctx)
        ac.register(ctx)
    assert not ctx.engines
    assert ctx.commands and ctx.tools
    assert "signature" in ac.compatibility_problem()
    assert len(posts) == 1 and posts[0][2] == "incompatible-core"
    assert sum("stock compressor" in record.message for record in caplog.records) == 1
    assert "AdvancedCompressor" not in vars(ac)


def test_missing_compressor_falls_back_before_engine_import(ac, monkeypatch):
    fake_core(monkeypatch, Compatible)
    del sys.modules["agent.context_compressor"].ContextCompressor
    monkeypatch.setattr(ac.log, "_advanced_compression_warned", False, raising=False)
    monkeypatch.setattr(ac.notices, "post", lambda *args, **kwargs: None)
    ctx = Context()
    ac.register(ctx)
    assert not ctx.engines and ctx.commands and ctx.tools
    assert "cannot import ContextCompressor" in ac.compatibility_problem()


def test_engine_import_failure_keeps_surfaces(ac, monkeypatch):
    monkeypatch.setattr(ac, "core_shape_problems", lambda: [])
    monkeypatch.setattr(ac.log, "_advanced_compression_warned", False, raising=False)
    monkeypatch.setattr(ac, "_compatibility_problem", None)
    monkeypatch.setattr(ac.notices, "post", lambda *args, **kwargs: None)
    real_import = builtins.__import__

    def fail_engine(name, *args, **kwargs):
        if name == "engine" and kwargs.get("level", args[3] if len(args) > 3 else 0) == 1:
            raise ImportError("simulated engine import failure")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fail_engine)
    ctx = Context()
    ac.register(ctx)
    assert not ctx.engines
    assert ctx.commands and ctx.tools
    assert "ImportError" in ac.compatibility_problem()
    assert "AdvancedCompressor" not in vars(ac)


def test_stock_core_shape_when_available(ac):
    pytest.importorskip("agent.context_compressor")
    assert ac.core_shape_problems() == []


class NewKeyword(Compatible):
    def should_compress_info(self, prompt_tokens=None, *, ignore_cooldown=False):
        pass


def test_override_check_compares_signatures(ac):
    class Old(NewKeyword):  # 0.1.4's override
        def should_compress_info(self, prompt_tokens=None):
            pass

    class PassThrough(NewKeyword):
        def should_compress_info(self, prompt_tokens=None, *args, **kwargs):
            pass

        def update_model(self, *args, **kwargs):
            pass

    class ExtraRequired(NewKeyword):
        def update_model(self, extra, **kwargs):
            pass

    class Renamed(NewKeyword):
        def should_compress_info(self, tokens=None, **kwargs):
            pass

    assert ac.override_problems(Old, NewKeyword) == ["Old.should_compress_info does not accept ignore_cooldown"]
    assert ac.override_problems(Old, Compatible) == []
    assert ac.override_problems(PassThrough, NewKeyword) == []
    assert ac.override_problems(ExtraRequired, NewKeyword) == ["ExtraRequired.update_model requires extra"]
    assert ac.override_problems(Renamed, NewKeyword) == ["Renamed.should_compress_info does not accept prompt_tokens"]


def test_installed_core_accepts_every_override(ac):
    core = pytest.importorskip("agent.context_compressor").ContextCompressor
    import advanced_compression.engine as engine
    assert ac.override_problems(engine.AdvancedCompressor, core) == []


def test_signature_mismatch_falls_back_to_stock(ac, monkeypatch):
    core = pytest.importorskip("agent.context_compressor").ContextCompressor
    import advanced_compression.engine as engine

    def future_core(self, prompt_tokens=None, *, added_later=False):
        return False, None

    def narrow_override(self, prompt_tokens=None):
        return False, None

    monkeypatch.setattr(core, "should_compress_info", future_core)
    monkeypatch.setattr(ac.log, "_advanced_compression_warned", False, raising=False)
    monkeypatch.setattr(ac, "_compatibility_problem", None)
    posts = []
    monkeypatch.setattr(ac.notices, "post", lambda *args, **kwargs: posts.append(args))
    ctx = Context()
    ac.register(ctx)  # the shipped override takes a keyword this plugin has never seen
    assert len(ctx.engines) == 1 and ac.compatibility_problem() is None and not posts

    monkeypatch.setattr(engine.AdvancedCompressor, "should_compress_info", narrow_override)
    ctx = Context()
    ac.register(ctx)
    assert not ctx.engines and ctx.commands and ctx.tools
    assert "should_compress_info does not accept added_later" in ac.compatibility_problem()
    assert len(posts) == 1 and posts[0][2] == "incompatible-core"
