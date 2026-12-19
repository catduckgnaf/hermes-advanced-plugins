"""Live edits follow stock derivation without mutating its private trigger state."""
import pytest

pytest.importorskip("agent.context_compressor")


@pytest.fixture
def engine_mod(ac):
    import advanced_compression.engine as engine
    return engine


def test_edit_tracks_stock_across_runtime_changes(engine_mod):
    from agent.context_compressor import ContextCompressor
    initial = {"compression": {"threshold": 0.5}}
    edited = {"compression": {"threshold": 0.35, "tail_mode": "legacy",
                              "target_ratio": 0.3, "model_thresholds": {"other": 0.6}}}
    eng = engine_mod.AdvancedCompressor.from_config(initial)
    eng.update_model("first", 1_000_000, provider="p", base_url="http://local", max_tokens=100_000)
    kw = engine_mod.compressor_kwargs(edited)
    assert eng.apply_core_kwargs(kw)
    stock = ContextCompressor(model="first", quiet_mode=True, **kw)
    stock.update_model("first", 1_000_000, provider="p", base_url="http://local", max_tokens=100_000)
    assert (eng.threshold_percent, eng.threshold_tokens, eng.tail_token_budget) == (
        stock.threshold_percent, stock.threshold_tokens, stock.tail_token_budget)
    eng.update_model("other", 800_000, provider="p", base_url="http://local", max_tokens=50_000)
    stock.update_model("other", 800_000, provider="p", base_url="http://local", max_tokens=50_000)
    assert (eng.threshold_percent, eng.threshold_tokens, eng.tail_token_budget) == (
        stock.threshold_percent, stock.threshold_tokens, stock.tail_token_budget)
    eng.context_length = 700_000
    eng.apply_core_kwargs(kw)
    stock.update_model("other", 700_000, provider="p", base_url="http://local", max_tokens=50_000)
    assert (eng.threshold_percent, eng.threshold_tokens, eng.tail_token_budget) == (
        stock.threshold_percent, stock.threshold_tokens, stock.tail_token_budget)


def test_unedited_and_unchanged_settings_do_not_overwrite_runtime(engine_mod):
    cfg = {"compression": {"threshold": 0.5}}
    eng = engine_mod.AdvancedCompressor.from_config(cfg)
    eng.update_model("model", 1_000_000)
    eng.threshold_tokens = 123_456
    assert not eng.apply_core_kwargs(engine_mod.compressor_kwargs(cfg))
    assert eng.threshold_tokens == 123_456
    edited = engine_mod.compressor_kwargs({"compression": {"threshold": 0.4}})
    assert eng.apply_core_kwargs(edited)
    eng.threshold_tokens = 111_111
    assert not eng.apply_core_kwargs(edited)
    assert eng.threshold_tokens == 111_111


def test_auxiliary_ceiling_survives_live_edit(engine_mod):
    eng = engine_mod.AdvancedCompressor.from_config({})
    eng.update_model("model", 1_000_000)
    eng._aux_context_ceiling = 100_000
    eng.apply_core_kwargs(engine_mod.compressor_kwargs({"compression": {"threshold": 0.6}}))
    assert eng.threshold_tokens == 100_000
    assert eng._aux_context_ceiling == 100_000


def test_missing_public_setter_disables_only_live_apply(engine_mod, monkeypatch):
    core = engine_mod._core.ContextCompressor
    eng = engine_mod.AdvancedCompressor.from_config({})
    eng.update_model("model", 1_000_000)
    old = eng.threshold_tokens
    monkeypatch.setattr(core, "threshold_tokens", property(core.threshold_tokens.fget))
    assert not eng.apply_core_kwargs(engine_mod.compressor_kwargs({"compression": {"threshold": 0.9}}))
    assert eng.threshold_tokens == old
    assert eng.name == "advanced-compression"
