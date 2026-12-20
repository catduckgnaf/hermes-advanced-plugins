"""Runtime self-configuration: ``/advanced-compression status|set`` and the ``advanced_compression_config`` tool.

* ``status``: the effective settings, where each came from (``profile`` = this profile's ``config.yaml``,
  ``config`` = another config layer Hermes merged in, ``default`` = the schema default), the core
  ``compression:`` values the engine applies, and the last few lines of ``summaries.jsonl``.
* ``set key=value ...``: validated against ``config_schema`` in ``plugin.yaml`` (core's
  ``validate_config_schema()`` for types, where any warning is a rejection, plus ``choices``/``min``/``max``
  from the same schema), then written as ``plugins.entries.advanced-compression.settings.<key>`` to the
  active profile's ``config.yaml`` with ``read_raw_config()`` + ``atomic_config_write()``. All or nothing.
  Never ``save_config()``, which always writes the root ``HERMES_HOME`` config.

Plugin settings are re-read at every compaction, so a ``set`` applies at the next one. Core
``compression:`` keys are core's, not this plugin's: ``set`` refuses them, and the engine picks up a
hand edit at its next compaction check (``engine.AdvancedCompressor.should_compress_info``).
``context.engine`` and the ``auxiliary.advanced_compression`` model slot are out of scope.
"""
from __future__ import annotations

import json
import os
import shlex
from collections import deque
from pathlib import Path
from typing import Any, Iterable, Mapping

PLUGIN = "advanced-compression"
LEDGER_LINES = 5
_MANIFEST = Path(__file__).resolve().parent / "plugin.yaml"
_SCHEMA: dict[str, dict[str, Any]] = {}

# key prefix -> why set refuses it. Checked before the schema, so these never reach config.
OUT_OF_SCOPE = {
    "context": "context.engine picks the engine when a session starts; change it in config.yaml and start a new session.",
    "engine": "context.engine picks the engine when a session starts; change it in config.yaml and start a new session.",
    "auxiliary": "the auxiliary.advanced_compression model slot (provider, model, timeout) is out of scope for set; "
                 "change it in config.yaml or hermes model.",
    "provider": "the model slot (auxiliary.advanced_compression) is out of scope for set.",
    "model": "the model slot (auxiliary.advanced_compression) is out of scope for set.",
    "base_url": "the model slot (auxiliary.advanced_compression) is out of scope for set.",
    "timeout": "the model slot (auxiliary.advanced_compression) is out of scope for set.",
    "compression": "compression.* is core's own section, not this plugin's settings; edit it in the profile's "
                   "config.yaml. The running session applies it at its next compaction check, no restart.",
}


class Refused(ValueError):
    """``set`` refused the change; nothing was written."""


def schema() -> dict[str, dict[str, Any]]:
    """``config_schema`` from this plugin's ``plugin.yaml`` (the one list of settings and their rules)."""
    if not _SCHEMA:
        import hermes_yaml as yaml  # core's YAML (ruamel); core does not ship PyYAML
        data = yaml.safe_load(_MANIFEST.read_text(encoding="utf-8")) or {}
        _SCHEMA.update({str(k): dict(v) for k, v in (data.get("config_schema") or {}).items() if isinstance(v, Mapping)})
    return _SCHEMA


def _entry(cfg: Mapping[str, Any]) -> Mapping[str, Any]:
    return (((cfg.get("plugins") or {}).get("entries") or {}).get(PLUGIN)) or {}


def _settings_of(cfg: Mapping[str, Any]) -> dict[str, Any]:
    entry = _entry(cfg)  # same lookup as engine.plugin_settings
    return dict(entry.get("settings") or entry.get("config") or {})


# ---- set -------------------------------------------------------------------------------------------

def parse_assignments(text: str | Iterable[str] | Mapping[str, Any]) -> dict[str, Any]:
    """``"mode=rules hybrid_max_tokens=2400"`` (or a mapping) -> ``{key: value}``, values typed by the schema."""
    if isinstance(text, Mapping):
        return {str(k).strip(): v for k, v in text.items()}
    words = shlex.split(text) if isinstance(text, str) else list(text)
    out: dict[str, Any] = {}
    for word in words:
        key, sep, raw = word.partition("=")
        if not sep or not key.strip():
            raise Refused(f"expected key=value, got {word!r}")
        out[key.strip()] = _typed(key.strip(), raw)
    return out


def _typed(key: str, raw: str) -> Any:
    """Command-line text to the schema's type: YAML scalars for numbers, booleans and lists, text for strings."""
    import hermes_yaml as yaml  # core's YAML (ruamel); core does not ship PyYAML
    spec = schema().get(key.rsplit(".", 1)[-1] if key.startswith("plugins.") else key, {})
    choices = spec.get("choices", spec.get("enum"))
    # A listed choice stays text: YAML 1.1 would turn "off" or "false" into a boolean.
    if str(spec.get("type") or "").lower() in ("str", "string", "secret") or (
            isinstance(choices, list) and raw in [str(c) for c in choices]):
        return raw
    try:
        value = yaml.safe_load(raw) if raw.strip() else ""
    except Exception:  # not YAML: keep the text
        return raw
    return raw if value is None else value


def _scope_error(key: str) -> str | None:
    head = key.split(".", 1)[0]
    if head == "plugins":  # a full path: accept only this plugin's settings.<key>
        prefix = f"plugins.entries.{PLUGIN}.settings."
        return None if key.startswith(prefix) else f"{key}: only plugins.entries.{PLUGIN}.settings.<key> can be set."
    reason = OUT_OF_SCOPE.get(head)
    return f"{key}: {reason}" if reason else None


def check(settings: Mapping[str, Any]) -> list[str]:
    """Every problem with *settings* against the schema: core's type warnings, then choices and ranges."""
    sch = schema()
    try:
        from hermes_cli.plugins_manifest import validate_config_schema
        problems = list(validate_config_schema(PLUGIN, sch, settings))
    except ImportError:  # pragma: no cover - every supported core has it
        problems = []
    for key, value in settings.items():
        spec = sch.get(key)
        if spec is None:
            continue
        choices = spec.get("choices", spec.get("enum"))
        if isinstance(choices, list) and choices:
            allowed = [str(c) for c in choices]
            # An unquoted `off` / `false` in config.yaml loads as a YAML 1.1 boolean; accept its spellings.
            spellings = [str(value).lower(), "on" if value else "off"] if isinstance(value, bool) else [str(value)]
            if not any(v in allowed for v in spellings):
                problems.append(f"{key} must be one of {', '.join(map(str, choices))} (got {value!r})")
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            if "min" in spec and value < spec["min"]:
                problems.append(f"{key} must be >= {spec['min']} (got {value!r})")
            if "max" in spec and value > spec["max"]:
                problems.append(f"{key} must be <= {spec['max']} (got {value!r})")
    return problems


def set_settings(changes: str | Iterable[str] | Mapping[str, Any]) -> dict[str, Any]:
    """Validate *changes* and write them to the active profile's config.yaml, all or nothing.

    Returns ``{"path", "changed": {key: [old, new]}}``; raises :class:`Refused` with every reason when
    anything is wrong, in which case the file is untouched."""
    updates = parse_assignments(changes)
    if not updates:
        raise Refused("nothing to set: give key=value pairs")
    errors = [e for e in (_scope_error(k) for k in updates) if e]
    if errors:
        raise Refused("; ".join(errors))
    updates = {k.rsplit(".", 1)[-1] if k.startswith("plugins.") else k: v for k, v in updates.items()}
    # Never let the model grant network consent, including legacy spellings.
    protected = {'embedding', 'rerank', 'evidence', 'embedding_url', 'rerank_url',
                 'owner_embedding_url', 'owner_rerank_url'}
    if protected.intersection(updates):
        raise Refused('Only the owner can configure transcript network access in plugin settings.')
    sch = schema()
    unknown = sorted(k for k in updates if k not in sch)
    if unknown:
        raise Refused(f"not a setting: {', '.join(unknown)} (known: {', '.join(sorted(sch))})")

    from hermes_cli.config import atomic_config_write, get_config_path, read_raw_config
    path = Path(get_config_path())
    raw = read_raw_config()
    if path.exists() and not raw:
        raise Refused(f"{path} could not be read; refusing to write over it")
    raw = dict(raw)  # read_raw_config already deep-copies; this only drops any wrapper type
    entry = raw.setdefault("plugins", {}).setdefault("entries", {}).setdefault(PLUGIN, {})
    if not isinstance(entry, dict):
        raise Refused(f"plugins.entries.{PLUGIN} in {path} is not a mapping")
    # Older configs keep these under `config:`; the engine reads `settings` first, then `config`.
    block_key = "config" if "settings" not in entry and isinstance(entry.get("config"), dict) else "settings"
    block = entry.setdefault(block_key, {})
    if not isinstance(block, dict):
        raise Refused(f"plugins.entries.{PLUGIN}.{block_key} in {path} is not a mapping")
    merged = {**block, **updates}
    problems = check(merged)
    if problems:
        raise Refused("; ".join(problems))
    changed = {k: [block.get(k), v] for k, v in updates.items() if block.get(k) != v or k not in block}
    if not changed:
        return {"path": str(path), "changed": {}}
    block.update(updates)
    atomic_config_write(path, raw)
    return {"path": str(path), "changed": changed}


# ---- status ----------------------------------------------------------------------------------------

def _hermes_home() -> str:
    try:
        from hermes_constants import get_hermes_home
        return str(get_hermes_home())
    except Exception:
        return os.path.expanduser(os.environ.get("HERMES_HOME", "~/.hermes"))


def ledger_tail(n: int = LEDGER_LINES, home: str | None = None) -> list[dict[str, Any]]:
    """Read the plugin-data ledger, falling back to the legacy file if it is absent."""
    home_dir = home or _hermes_home()
    path = os.path.join(home_dir, "plugin-data", "advanced-compression", "summaries.jsonl")
    legacy = os.path.join(home_dir, "advanced-compression", "summaries.jsonl")
    rows: deque[dict[str, Any]] = deque(maxlen=n)
    try:
        try:
            fh = open(path, encoding="utf-8")
        except FileNotFoundError:
            fh = open(legacy, encoding="utf-8")
        with fh:
            for line in fh:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict):  # valid JSON that is not a record (null, [], 3) is skipped too
                    rows.append(row)
    except OSError:
        return []
    return list(rows)


def status() -> dict[str, Any]:
    """Effective settings with their source, the core compression values, and the ledger tail."""
    from hermes_cli.config import get_config_path, read_raw_config
    from .settings import _load_config, compressor_kwargs, local_route_configured
    from . import compatibility_problem
    merged_cfg, raw_cfg = _load_config(), read_raw_config()
    in_profile, in_merged = _settings_of(raw_cfg), _settings_of(merged_cfg)
    settings = {}
    for key, spec in schema().items():
        if key in in_profile:
            settings[key] = {"value": in_profile[key], "source": "profile"}
        elif key in in_merged:
            settings[key] = {"value": in_merged[key], "source": "config"}
        else:
            settings[key] = {"value": spec.get("default"), "source": "default"}
    notes = []
    problem = compatibility_problem()
    if problem:
        notes.append(f"Advanced Compression unavailable ({problem}); Hermes uses its stock compressor.")
    if settings["mode"]["value"] in ("hybrid", "full") and not local_route_configured(merged_cfg):
        notes.append(f"mode {settings['mode']['value']} runs as validate: auxiliary.advanced_compression is not set")
    raw_comp = raw_cfg.get("compression") or {}
    merged_comp = merged_cfg.get("compression") or {}
    core_defaults = _core_compression_defaults()
    core = compressor_kwargs(merged_cfg)

    def _comp_source(kwarg: str) -> str:
        # load_config() backfills core's DEFAULT_CONFIG, so a merged key that still holds core's default
        # is a default, not another config layer.
        ck = _core_key(kwarg)
        if ck in raw_comp:
            return "profile"
        if ck in merged_comp and (ck not in core_defaults or merged_comp[ck] != core_defaults[ck]):
            return "config"
        return "default"

    return {"config_path": str(get_config_path()), "settings": settings,
            "engine_available": not bool(problem),
            "compression": {k: {"value": v, "source": _comp_source(k)}
                            for k, v in core.items()},
            "problems": check({k: v["value"] for k, v in settings.items() if v["source"] != "default"}),
            "notes": notes, "recent": ledger_tail()}


def _core_compression_defaults() -> Mapping[str, Any]:
    """Core's own ``compression:`` defaults (what ``load_config()`` merges under every config)."""
    try:
        from hermes_cli.config import DEFAULT_CONFIG
        return DEFAULT_CONFIG.get("compression") or {}
    except Exception:
        return {}


def _core_key(kwarg: str) -> str:
    """compressor_kwargs name -> its ``compression:`` key."""
    return {"threshold_percent": "threshold", "summary_target_ratio": "target_ratio",
            "threshold_tokens_cap": "threshold_tokens"}.get(kwarg, kwarg)


def format_status(st: Mapping[str, Any]) -> str:
    lines = [f"Advanced Compression ({st['config_path']})", "", "Settings:"]
    for key, s in st["settings"].items():
        lines.append(f"  {key} = {json.dumps(s['value'])}  [{s['source']}]")
    heading = ("Core compression (applied at the next compaction check):" if st.get("engine_available", True)
               else "Core compression (Advanced Compression unavailable; stock behavior applies):")
    lines += ["", heading]
    for key, s in st["compression"].items():
        lines.append(f"  {_core_key(key)} = {json.dumps(s['value'])}  [{s['source']}]")
    for p in st["problems"]:
        lines.append(f"Problem: {p}")
    for n in st["notes"]:
        lines.append(f"Note: {n}")
    lines += ["", "Recent compactions:"]
    if not st["recent"]:
        lines.append("  none recorded")
    for r in st["recent"]:
        what = f"route={r.get('route')} mode={r.get('mode')} {r.get('seconds')}s"
        if r.get("error"):
            what += f" error={r['error']}"
        lines.append(f"  {r.get('ts')}: {what}")
    return "\n".join(lines)


# ---- surfaces --------------------------------------------------------------------------------------

USAGE = "status | set key=value [key=value ...]"


def command(raw_args: str = "") -> str:
    """``/advanced-compression status`` or ``/advanced-compression set key=value ...``."""
    sub, _, rest = (raw_args or "").strip().partition(" ")
    sub = sub.lower() or "status"
    try:
        if sub == "status":
            return format_status(status())
        if sub == "set":
            out = set_settings(rest)
            if not out["changed"]:
                return "No change: those values are already set."
            changes = ", ".join(f"{k}: {json.dumps(o)} -> {json.dumps(n)}" for k, (o, n) in out["changed"].items())
            return f"Saved to {out['path']}: {changes}. Applies at the next compaction, no restart."
    except Refused as exc:
        return f"Not changed: {exc}"
    except Exception as exc:  # a write the core helper refused, an unreadable file: report, never raise
        return f"Not changed: {type(exc).__name__}: {exc}"
    return f"Usage: /advanced-compression {USAGE}"


TOOL_SCHEMA = {
    "name": "advanced_compression_config",
    "description": (
        "Read or change Advanced Compression's own settings for this profile. action=status returns the effective "
        "settings, where each came from, and the last few compactions. action=set validates the given settings "
        "against the plugin's schema and saves them to this profile's config.yaml, all or nothing; they apply at the "
        "next compaction without a restart. Only the plugin's settings can be set (e.g. mode, hybrid_max_tokens); "
        "context.engine, the model slot and core compression keys are refused."),
    "parameters": {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["status", "set"]},
            "settings": {"type": "object", "description": "For set: {setting: value}, e.g. {\"mode\": \"rules\"}."},
        },
        "required": ["action"],
    },
}


def tool(args: Any, **_: Any) -> str:
    try:
        args = args if isinstance(args, dict) else json.loads(args or "{}")
        action = str(args.get("action") or "status")
        if action == "status":
            return json.dumps({"ok": True, **status()}, default=str)
        if action == "set":
            return json.dumps({"ok": True, **set_settings(args.get("settings") or {}),
                               "applies": "next compaction"}, default=str)
        return json.dumps({"ok": False, "error": f"unknown action {action!r}; use status or set"})
    except Refused as exc:
        return json.dumps({"ok": False, "error": str(exc), "written": False})
    except Exception as exc:
        return json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}", "written": False})
