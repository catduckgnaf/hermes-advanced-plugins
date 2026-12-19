"""Configuration helpers independent of the core compressor implementation."""
from __future__ import annotations

from typing import Any

PLUGIN = "advanced-compression"
TASK = "advanced_compression"


def _load_config_strict() -> dict[str, Any] | None:
    try:
        from hermes_cli.config import load_config_readonly
        return load_config_readonly() or {}
    except Exception:
        try:
            from hermes_cli.config import load_config
            return load_config() or {}
        except Exception:
            return None


def _load_config() -> dict[str, Any]:
    return _load_config_strict() or {}


def local_route_configured(cfg: dict[str, Any]) -> bool:
    task = ((cfg.get("auxiliary") or {}).get(TASK)) or {}
    return bool(str(task.get("provider") or "").strip() not in ("", "auto") or task.get("base_url"))


def _num(value: Any, default: Any, cast=float) -> Any:
    try:
        return cast(value) if value is not None else default
    except (TypeError, ValueError):
        return default


def compressor_kwargs(cfg: dict[str, Any]) -> dict[str, Any]:
    """Derive core compressor constructor settings without importing core."""
    c = cfg.get("compression") or {}
    cap = c.get("threshold_tokens")
    return dict(
        threshold_percent=_num(c.get("threshold"), 0.5), protect_first_n=max(0, _num(c.get("protect_first_n"), 3, int)),
        protect_last_n=_num(c.get("protect_last_n"), 20, int), summary_target_ratio=_num(c.get("target_ratio"), 0.2),
        abort_on_summary_failure=str(c.get("abort_on_summary_failure", False)).strip().lower() in ("1", "true", "yes", "on"),
        model_thresholds={str(k): float(v) for k, v in (c.get("model_thresholds") or {}).items()
                          if isinstance(v, (int, float)) and not isinstance(v, bool)},
        threshold_tokens_cap=_num(cap, None, int) if cap is not None else None,
        proactive_prune_tokens=max(0, _num(c.get("proactive_prune_tokens"), 0, int)),
        proactive_prune_min_result_chars=_num(c.get("proactive_prune_min_result_chars"), 8000, int),
        proactive_prune_min_reclaim_tokens=max(0, _num(c.get("proactive_prune_min_reclaim_tokens"), 4096, int)),
        min_tail_user_messages=max(1, _num(c.get("min_tail_user_messages"), 1, int)),
        tail_mode=str(c.get("tail_mode", "lean")).strip().lower())
