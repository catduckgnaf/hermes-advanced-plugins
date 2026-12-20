"""Runtime self-configuration (#52): status, set, the tool, and the live apply of core compression settings.

Against real Hermes core: the write goes through core's config helpers, scoped to a profile home bound the way
a multi-profile gateway binds one (a context-local home override over a different ``HERMES_HOME``)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

pytest.importorskip("agent.context_compressor", reason="Hermes core not on sys.path (set HERMES_AGENT_REPO)")
yaml = pytest.importorskip("hermes_yaml")  # core's YAML; core does not ship PyYAML

PROFILE_CFG = {
    "model": {"default": "keep-me"},
    "compression": {"threshold": 0.5, "protect_last_n": 20, "tail_mode": "lean"},
    "auxiliary": {"advanced_compression": {"provider": "local-llm", "model": "local-model"}},
    "plugins": {"entries": {"advanced-compression": {"settings": {"mode": "hybrid", "hybrid_max_tokens": 1600}}}},
}
ROOT_CFG = {"model": {"default": "root-model"},
            "plugins": {"entries": {"advanced-compression": {"settings": {"mode": "validate"}}}}}


def _write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def _read(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


@pytest.fixture
def homes(tmp_path, monkeypatch):
    """A root HERMES_HOME and a profile home bound context-locally, each with its own config.yaml."""
    from hermes_constants import reset_hermes_home_override, set_hermes_home_override
    root, profile = tmp_path / "root", tmp_path / "root" / "profiles" / "work"
    _write(root / "config.yaml", ROOT_CFG)
    _write(profile / "config.yaml", PROFILE_CFG)
    monkeypatch.setenv("HERMES_HOME", str(root))
    token = set_hermes_home_override(profile)
    try:
        yield root, profile
    finally:
        reset_hermes_home_override(token)


@pytest.fixture
def rt(ac):
    import advanced_compression.runtime as runtime
    return runtime


def test_schema_covers_every_pipeline_setting(rt, ac):
    import advanced_compression.pipeline as pipeline
    schema = rt.schema()
    missing = set(pipeline.DEFAULTS) - set(schema)
    assert not missing, f"config_schema lacks {missing}"
    for key in ("owner_embedding_url", "embedding_model", "embedding_timeout", "embedding_top_k",
                "owner_rerank_url", "rerank_model", "rerank_timeout", "rerank_top_k"):
        assert key in schema
    # Defaults in the schema are the ones the code uses (rules_fallback's runtime default lives in the engine).
    for key, value in pipeline.DEFAULTS.items():
        if key != "rules_fallback":
            assert schema[key]["default"] == value, key
    assert schema["rules_fallback"]["default"] == "last"
    # Core's validator accepts every default.
    from hermes_cli.plugins_manifest import validate_config_schema
    assert validate_config_schema("advanced-compression", schema, {k: s["default"] for k, s in schema.items()}) == []
    assert rt.check({k: s["default"] for k, s in schema.items()}) == []


@pytest.mark.parametrize('key,value', [('embedding', True), ('rerank', True), ('evidence', 'embed'),
    ('embedding_url', 'https://example.invalid'), ('rerank_url', 'https://example.invalid'),
    ('owner_embedding_url', 'https://example.invalid'), ('owner_rerank_url', 'https://example.invalid')])
def test_owner_only(rt, homes, key, value):
    path = homes[1] / 'config.yaml'
    before = path.read_bytes()
    for prefix in ('', 'plugins.entries.advanced-compression.settings.'):
        with pytest.raises(rt.Refused):
            rt.set_settings({'mode': 'rules', prefix + key: value})
        assert path.read_bytes() == before


def test_set_validates_and_writes_the_profile_config_only(rt, homes):
    root, profile = homes
    from hermes_cli.config import get_config_path
    assert Path(get_config_path()) == profile / "config.yaml"  # the profile's file, not the root HERMES_HOME
    root_before = (root / "config.yaml").read_bytes()

    out = rt.set_settings("mode=rules hybrid_max_tokens=2400 hybrid_verify=true embedding_model=123")
    assert out["changed"] == {"mode": ["hybrid", "rules"], "hybrid_max_tokens": [1600, 2400],
                              "hybrid_verify": [None, True], "embedding_model": [None, "123"]}
    saved = _read(profile / "config.yaml")
    settings = saved["plugins"]["entries"]["advanced-compression"]["settings"]
    assert settings == {"mode": "rules", "hybrid_max_tokens": 2400, "hybrid_verify": True, "embedding_model": "123"}
    # Nothing else in the profile changed, and the root config is byte-for-byte untouched.
    assert {k: v for k, v in saved.items() if k != "plugins"} == {k: v for k, v in PROFILE_CFG.items() if k != "plugins"}
    assert (root / "config.yaml").read_bytes() == root_before


def test_set_applies_at_the_next_compaction(rt, homes, ac):
    import advanced_compression.engine as engine
    rt.set_settings("mode=rules")
    assert engine.plugin_settings(engine._load_config())["mode"] == "rules"  # what _call_summary_llm reads


@pytest.mark.parametrize("args, reason", [
    ("mode=fast", "mode must be one of"),
    ("hybrid_max_tokens=lots", "hybrid_max_tokens should be int"),
    ("hybrid_max_tokens=0", "must be >= 1"),
    ("hybrid_temperature=3", "must be <= 2"),
    ("hybrid_verify=maybe", "hybrid_verify should be bool"),
    ("no_such_setting=1", "not a setting"),
    ("mode", "expected key=value"),
])
def test_invalid_value_writes_nothing(rt, homes, args, reason):
    _, profile = homes
    before = (profile / "config.yaml").read_bytes()
    with pytest.raises(rt.Refused, match=reason):
        rt.set_settings(args)
    assert (profile / "config.yaml").read_bytes() == before


def test_one_bad_value_rejects_the_whole_set(rt, homes):
    _, profile = homes
    before = (profile / "config.yaml").read_bytes()
    with pytest.raises(rt.Refused):
        rt.set_settings("mode=rules notify=loud")
    assert (profile / "config.yaml").read_bytes() == before
    assert "Not changed" in rt.command("set mode=rules notify=loud")
    assert (profile / "config.yaml").read_bytes() == before


@pytest.mark.parametrize("key", ["context.engine=compressor", "engine=compressor",
                                 "auxiliary.advanced_compression.model=other", "model=other", "provider=x",
                                 "compression.threshold=0.6", "plugins.entries.other.settings.mode=rules"])
def test_out_of_scope_keys_are_refused_without_touching_config(rt, homes, key):
    _, profile = homes
    before = (profile / "config.yaml").read_bytes()
    with pytest.raises(rt.Refused):
        rt.set_settings(key)
    reply = json.loads(rt.tool({"action": "set", "settings": dict([key.split("=", 1)])}))
    assert reply["ok"] is False and reply["written"] is False
    assert (profile / "config.yaml").read_bytes() == before


def test_full_settings_path_is_accepted(rt, homes):
    _, profile = homes
    rt.set_settings("plugins.entries.advanced-compression.settings.notify=off")
    assert _read(profile / "config.yaml")["plugins"]["entries"]["advanced-compression"]["settings"]["notify"] == "off"


def test_status_reads_ledger_and_sources(rt, homes):
    _, profile = homes
    ledger = profile / "plugin-data" / "advanced-compression" / "summaries.jsonl"
    ledger.parent.mkdir(parents=True)
    rows = [{"ts": i, "route": "hybrid", "mode": "hybrid", "seconds": i / 10} for i in range(8)]
    rows.append({"ts": 99, "route": None, "mode": "rules", "seconds": 0.1, "error": "SummaryRejected"})
    ledger.write_text("\n".join(json.dumps(r) for r in rows) + "\nnot json\nnull\n[]\n3\n", encoding="utf-8")

    st = rt.status()
    assert st["config_path"] == str(profile / "config.yaml")
    assert st["settings"]["mode"] == {"value": "hybrid", "source": "profile"}
    assert st["settings"]["hybrid_detail"] == {"value": "compact", "source": "default"}
    assert st["compression"]["threshold_percent"]["source"] == "profile"
    assert st["compression"]["summary_target_ratio"]["source"] == "default"
    assert [r["ts"] for r in st["recent"]] == [4, 5, 6, 7, 99]  # last 5 valid records; bad lines and non-records skipped
    text = rt.command("status")
    assert "mode = \"hybrid\"  [profile]" in text and "error=SummaryRejected" in text
    assert json.loads(rt.tool({"action": "status"}))["recent"][-1]["error"] == "SummaryRejected"


def test_ledger_tail_falls_back_to_legacy_only_when_new_file_is_absent(rt, homes):
    _, profile = homes
    legacy = profile / "advanced-compression" / "summaries.jsonl"
    legacy.parent.mkdir(parents=True)
    legacy.write_text('{"ts": 1}\n', encoding="utf-8")
    assert rt.ledger_tail() == [{"ts": 1}]

    current = profile / "plugin-data" / "advanced-compression" / "summaries.jsonl"
    current.parent.mkdir(parents=True)
    current.write_text('{"ts": 2}\n', encoding="utf-8")
    assert rt.ledger_tail() == [{"ts": 2}]
    current.write_text('', encoding="utf-8")
    assert rt.ledger_tail() == []
    assert legacy.read_text(encoding="utf-8") == '{"ts": 1}\n'


def test_tool_set_round_trip(rt, homes):
    _, profile = homes
    reply = json.loads(rt.tool({"action": "set", "settings": {"mode": "full", "local_shape": "typed"}}))
    assert reply["ok"] is True and reply["changed"]["mode"] == ["hybrid", "full"]
    assert json.loads(rt.tool({"action": "set", "settings": {"mode": 3}}))["ok"] is False
    assert _read(profile / "config.yaml")["plugins"]["entries"]["advanced-compression"]["settings"]["mode"] == "full"


def test_rules_fallback_accepts_strings_and_booleans(rt, homes, ac):
    import advanced_compression.engine as engine
    rt.set_settings("rules_fallback=false")
    assert rt.status()["settings"]["rules_fallback"]["value"] == "false"  # a listed choice is saved as text
    assert rt.check({"rules_fallback": "false"}) == [] and rt.check({"rules_fallback": True}) == []
    assert rt.check({"rules_fallback": "sometimes"})
    assert engine.evidence.on("false") is False  # the engine's normalization of the Settings page's string


def test_register_adds_command_and_tool_only_with_the_general_loader(ac, monkeypatch):
    import advanced_compression.engine as engine
    monkeypatch.setattr(engine, "_load_config", lambda: PROFILE_CFG)

    class Full:
        engine = None
        llm = object()

        def __init__(self):
            self.commands, self.tools = {}, {}

        def register_context_engine(self, e):
            self.engine = e

        def register_auxiliary_task(self, key, **kw):
            pass

        def register_command(self, name, handler, **kw):
            self.commands[name] = handler

        def register_tool(self, name, toolset, schema, handler, **kw):
            self.tools[name] = (toolset, schema, handler)

    full = Full()
    ac.register(full)
    assert set(full.commands) == {"advanced-compression"}
    assert set(full.tools) == {"advanced_compression_config"}
    manifest = yaml.safe_load((Path(ac.__file__).parent / "plugin.yaml").read_text(encoding="utf-8"))
    assert manifest["provides_commands"] == ["advanced-compression"]
    assert manifest["provides_tools"] == ["advanced_compression_config"]

    class EngineOnly(Full):
        register_auxiliary_task = None

    engine_only = EngineOnly()
    ac.register(engine_only)
    assert engine_only.engine is not None and not engine_only.commands and not engine_only.tools


# ---- live apply of core compression settings ---------------------------------------------------------

def test_core_public_budget_setters_exist():
    from agent.context_compressor import ContextCompressor
    for name in ("threshold_tokens", "tail_token_budget"):
        assert getattr(ContextCompressor, name).fset is not None


def test_compression_edit_applies_at_the_next_check(homes, ac):
    import advanced_compression.engine as engine
    _, profile = homes
    eng = engine.AdvancedCompressor.from_config()
    eng.update_model(model="cloud-model", context_length=1_000_000, provider="p")
    before = eng.threshold_tokens
    budget_before = eng.tail_token_budget
    assert eng.should_compress_info(prompt_tokens=before - 1)[0] is False

    cfg = _read(profile / "config.yaml")
    cfg["compression"].update({"threshold": 0.6, "protect_last_n": 8, "tail_mode": "legacy", "target_ratio": 0.3})
    _write(profile / "config.yaml", cfg)
    eng.should_compress_info(prompt_tokens=0)

    assert eng.threshold_percent == pytest.approx(0.6)
    assert eng.threshold_tokens > before  # recomputed from the new percent, not the cached value
    assert eng.protect_last_n == 8 and eng.tail_mode == "legacy" and eng.summary_target_ratio == pytest.approx(0.3)
    assert eng.tail_token_budget != budget_before
    assert eng.should_compress_info(prompt_tokens=before + 1)[0] is False  # old trigger no longer fires


def test_unchanged_settings_keep_runtime_corrections(homes, ac):
    import advanced_compression.engine as engine
    eng = engine.AdvancedCompressor.from_config()
    eng.update_model(model="cloud-model", context_length=1_000_000, provider="p")
    eng.threshold_tokens = 1234  # a runtime correction core made
    eng.should_compress_info(prompt_tokens=0)
    assert eng.threshold_tokens == 1234


def test_yaml_boolean_spellings_of_choices_are_accepted(rt, homes):
    """`notify: off` unquoted in config.yaml is a YAML 1.1 boolean; it must not block every later set."""
    _, profile = homes
    cfg = _read(profile / "config.yaml")
    cfg["plugins"]["entries"]["advanced-compression"]["settings"].update({"notify": False, "evidence": False})
    _write(profile / "config.yaml", cfg)
    assert rt.status()["problems"] == []
    rt.set_settings("mode=rules")
    assert rt.set_settings("notify=inbox")["changed"] == {"notify": [False, "inbox"]}


def test_failed_config_read_preserves_live_settings(homes, ac, monkeypatch):
    import advanced_compression.engine as engine
    _, profile = homes
    eng = engine.AdvancedCompressor.from_config()
    eng.update_model(model="cloud-model", context_length=1_000_000, provider="p")
    cfg = _read(profile / "config.yaml")
    cfg["compression"].update({"threshold": 0.6, "protect_last_n": 8})  # non-default, so a reset would show
    _write(profile / "config.yaml", cfg)
    eng.should_compress_info(prompt_tokens=0)
    assert eng.protect_last_n == 8 and eng.threshold_percent == pytest.approx(0.6)

    monkeypatch.setattr(engine, "_load_config_strict", lambda: None)
    eng.should_compress_info(prompt_tokens=0)
    assert eng.protect_last_n == 8
    assert eng.threshold_percent == pytest.approx(0.6)


def test_status_available_when_engine_import_fails(rt, homes, ac, monkeypatch):
    import builtins
    real_import = builtins.__import__

    def guarded(name, *args, **kwargs):
        if name.endswith("engine"):
            raise ImportError("engine unavailable")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(ac, "_compatibility_problem", "missing ContextCompressor")
    monkeypatch.setattr(builtins, "__import__", guarded)
    assert "stock compressor" in rt.command("status")
    result = json.loads(rt.tool({"action": "status"}))
    assert result["ok"] and any("missing ContextCompressor" in note for note in result["notes"])


def test_status_reports_merged_core_compression_source(rt, homes, monkeypatch):
    import advanced_compression.settings as settings
    merged = {**PROFILE_CFG, "compression": {**PROFILE_CFG["compression"], "target_ratio": 0.35}}
    monkeypatch.setattr(settings, "_load_config", lambda: merged)
    st = rt.status()
    assert st["compression"]["threshold_percent"]["source"] == "profile"
    assert st["compression"]["summary_target_ratio"] == {"value": 0.35, "source": "config"}
    assert st["compression"]["proactive_prune_tokens"]["source"] == "default"


def test_core_default_backfilled_by_load_config_reports_default(rt, homes):
    """load_config() merges core's DEFAULT_CONFIG; a key holding core's default is not another layer."""
    from hermes_cli.config import DEFAULT_CONFIG
    st = rt.status()
    if "target_ratio" in (DEFAULT_CONFIG.get("compression") or {}):
        assert st["compression"]["summary_target_ratio"]["source"] == "default"
    assert st["compression"]["threshold_percent"]["source"] == "profile"
