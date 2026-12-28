"""The engine against real Hermes core: a ContextCompressor subclass whose summary call runs the pipeline."""
from __future__ import annotations

import json
import types

import pytest

from support import GOOD_SUMMARY, typed_request

pytest.importorskip("agent.context_compressor", reason="Hermes core not on sys.path (set HERMES_AGENT_REPO)")


@pytest.fixture
def engine_mod(ac):
    import advanced_compression.engine as engine
    return engine


CFG = {"compression": {"threshold": 0.4, "threshold_tokens": 400000, "protect_last_n": 20, "tail_mode": "lean"},
       "auxiliary": {"advanced_compression": {"provider": "local-llm", "model": "local-model"}},
       "plugins": {"entries": {"advanced-compression": {"settings": {"mode": "hybrid"}}}}}


def test_engine_is_core_compressor_with_core_settings(engine_mod):
    from agent.context_compressor import ContextCompressor
    eng = engine_mod.AdvancedCompressor.from_config(CFG)
    assert isinstance(eng, ContextCompressor) and eng.name == "advanced-compression"
    assert eng.tail_mode == "lean" and eng.protect_last_n == 20
    assert eng._config_threshold_percent == pytest.approx(0.4)
    eng.update_model(model="sonnet-latest", context_length=1_000_000, provider="cpa-main")
    assert eng.threshold_tokens <= 400000


def test_register_works_with_both_loaders(ac, engine_mod, monkeypatch):
    monkeypatch.setattr(engine_mod, "_load_config", lambda: CFG)

    class EngineOnly:  # what the context-engine loader passes: no register_auxiliary_task, no llm
        engine = None

        def register_context_engine(self, e):
            self.engine = e
    ctx = EngineOnly()
    ac.register(ctx)
    assert ctx.engine.name == "advanced-compression"

    class Full(EngineOnly):
        tasks = []
        llm = object()

        def register_auxiliary_task(self, key, **kw):
            self.tasks.append(key)
    full = Full()
    ac.register(full)
    assert full.tasks == ["advanced_compression"] and full.engine is not None
    assert engine_mod.plugin_llm() is Full.llm


def _patch(engine_mod, monkeypatch, cfg, local_content, core_text, tmp_path):
    from agent.context_compressor import ContextCompressor
    seen = {"local": [], "core": 0}

    class FakeLlm:
        def complete(self, **kw):
            seen["local"].append(kw)
            return types.SimpleNamespace(text=local_content)

    def fake_core(self, messages, prompt_started_at, *a, **k):
        seen["core"] += 1
        return core_text
    engine_mod.set_plugin_llm(FakeLlm())
    monkeypatch.setattr(ContextCompressor, "_call_summary_llm", fake_core)
    monkeypatch.setattr(engine_mod, "_load_config", lambda: cfg)
    monkeypatch.setattr(engine_mod, "_hermes_home", lambda: str(tmp_path))
    return seen


HYBRID = ("## Constraints & Preferences\n- ask before main\n\n## Active State\nfixed\n\n## Key Decisions\n- k\n\n"
          "## Errors & Fixes\n- KeyError fixed")


def test_summary_call_uses_local_task_first(engine_mod, monkeypatch, tmp_path):
    seen = _patch(engine_mod, monkeypatch, CFG, HYBRID, GOOD_SUMMARY, tmp_path)
    eng = engine_mod.AdvancedCompressor.from_config(CFG)
    out = eng._call_summary_llm(typed_request(), 0.0, frozenset())
    assert seen["core"] == 0 and seen["local"][0]["task"] == "advanced_compression"
    assert seen["local"][0]["purpose"] == "advanced-compression.summary"
    assert seen["local"][0]["max_tokens"] == 1600
    assert "## Completed Actions\n1. terminal" in out and "KeyError fixed" in out
    rows = [json.loads(l) for l in (tmp_path / "plugin-data" / "advanced-compression" / "summaries.jsonl").read_text().splitlines()]
    assert not (tmp_path / "advanced-compression" / "summaries.jsonl").exists()
    assert rows[-1]["route"] == "hybrid" and "content" not in rows[-1]


def test_without_local_route_only_core_runs_and_is_validated(engine_mod, monkeypatch, tmp_path):
    cfg = {**CFG, "auxiliary": {}}
    seen = _patch(engine_mod, monkeypatch, cfg, HYBRID, GOOD_SUMMARY, tmp_path)
    out = engine_mod.AdvancedCompressor.from_config(cfg)._call_summary_llm(typed_request(), 0.0)
    assert seen["local"] == [] and seen["core"] == 1 and out.startswith("## Historical")
    _patch(engine_mod, monkeypatch, cfg, HYBRID, "I'll continue with the deploy now and report back.", tmp_path)
    with pytest.raises(RuntimeError):
        engine_mod.AdvancedCompressor.from_config(cfg)._call_summary_llm(typed_request(), 0.0)


def test_clone_for_agent_is_a_fresh_engine(engine_mod, monkeypatch):
    monkeypatch.setattr(engine_mod, "_load_config", lambda: CFG)
    a = engine_mod.AdvancedCompressor.from_config(CFG)
    b = a.clone_for_agent()
    assert b is not a and type(b) is type(a)


def test_rules_replace_static_fallback_only_on_the_main_model_retry(engine_mod, monkeypatch, tmp_path):
    cfg = {**CFG, "auxiliary": {}}
    _patch(engine_mod, monkeypatch, cfg, HYBRID, "Sure, I'll keep going with the deploy now.", tmp_path)
    eng = engine_mod.AdvancedCompressor.from_config(cfg)
    with pytest.raises(RuntimeError):  # first pass: core's main-model retry must still get its turn
        eng._call_summary_llm(typed_request(), 0.0)
    eng._summary_model_fallen_back = True  # core set this before retrying on the main model
    out = eng._call_summary_llm(typed_request(), 0.0)
    assert "## Completed Actions\n1. terminal" in out


def test_fall_through_posts_one_inbox_notice(engine_mod, monkeypatch, tmp_path):
    _patch(engine_mod, monkeypatch, CFG, "## Active State\nonly one", GOOD_SUMMARY, tmp_path)
    posted = []
    monkeypatch.setattr(engine_mod.notices, "post", lambda home, profile, kind, text, **kw: posted.append((kind, text)))
    engine_mod.AdvancedCompressor.from_config(CFG)._call_summary_llm(typed_request(), 0.0)
    assert [k for k, _ in posted] == ["fell-through"] and "only 1 sections" in posted[0][1]
    cfg = {**CFG, "plugins": {"entries": {"advanced-compression": {"settings": {"notify": "off"}}}}}
    _patch(engine_mod, monkeypatch, cfg, "## Active State\nonly one", GOOD_SUMMARY, tmp_path)
    engine_mod.AdvancedCompressor.from_config(cfg)._call_summary_llm(typed_request(), 0.0)
    assert len(posted) == 1


def test_notices_name_the_profile_of_the_resolved_home(ac, engine_mod, monkeypatch, tmp_path):
    from hermes_constants import reset_hermes_home_override, set_hermes_home_override
    monkeypatch.setenv("HERMES_PROFILE", "another")  # one value per process, whatever profile this call is for
    home = tmp_path / "profiles" / "work"
    home.mkdir(parents=True)
    posted = []
    monkeypatch.setattr(ac.notices, "post", lambda home, profile, kind, text, **kw: posted.append((profile, kind)))
    _patch(engine_mod, monkeypatch, CFG, "## Active State\nonly one", GOOD_SUMMARY, home)
    engine_mod.AdvancedCompressor.from_config(CFG)._call_summary_llm(typed_request(), 0.0)
    monkeypatch.setattr(ac, "_compatibility_problem", None)
    monkeypatch.setattr(ac.log, "_advanced_compression_warned", False, raising=False)
    token = set_hermes_home_override(home)
    try:
        ac._fallback("test")
    finally:
        reset_hermes_home_override(token)
    assert posted == [("work", "fell-through"), ("work", "incompatible-core")]
    assert ac.notices.profile_of(str(tmp_path)) == "default"


def test_a_pinned_stall_retry_skips_the_local_route(engine_mod, monkeypatch, tmp_path):
    """After a silent stall core retries once with its fallback route pinned, to leave the stalled backend.
    Asking the local model again spent that retry on the backend that had just stalled."""
    from agent.context_compressor import pin_summary_route
    seen = _patch(engine_mod, monkeypatch, CFG, HYBRID, GOOD_SUMMARY, tmp_path)
    eng = engine_mod.AdvancedCompressor.from_config(CFG)
    with pin_summary_route({"label": "fallback_chain[0](p)", "provider": "p", "model": "m"}):
        out = eng._call_summary_llm(typed_request(), 0.0)
    assert seen["local"] == [] and seen["core"] == 1 and out.startswith("## Historical")
    eng._call_summary_llm(typed_request(), 0.0)
    assert len(seen["local"]) == 1  # only the pinned call skips it


def test_a_reply_cut_at_the_token_cap_loses_its_unfinished_section(engine_mod, monkeypatch, tmp_path):
    cut = HYBRID.replace("- KeyError fixed", "- the fix was to never")
    seen = _patch(engine_mod, monkeypatch, CFG, cut, GOOD_SUMMARY, tmp_path)
    llm = engine_mod.plugin_llm()
    complete = llm.complete
    used = {"tokens": 1600}
    monkeypatch.setattr(llm, "complete", lambda **kw: types.SimpleNamespace(
        text=complete(**kw).text, usage=types.SimpleNamespace(output_tokens=used["tokens"])), raising=False)
    eng = engine_mod.AdvancedCompressor.from_config(CFG)
    out = eng._call_summary_llm(typed_request(), 0.0)
    assert "the fix was to never" not in out and "## Errors & Fixes" in out  # the rules text stands in
    assert "ask before main" in out and seen["core"] == 0  # finished sections are kept
    used["tokens"] = 900
    assert "the fix was to never" in eng._call_summary_llm(typed_request(), 0.0)
