# Changelog

## 1.2.1

- Model escalation: after `escalation_threshold` (default 2) runs in a row on one model route that ended without finishing (crashed, timed out, gave up, worker lost, iteration budget exhausted, or blocked `capability`/`transient`), the gateway pass sets the card's model override to the next model in the escalation chain it has not tried, through core's `set_model_override`, and comments once. `needs_input`, dependency and approval-gate blocks end the streak. A used-up chain gets one comment and one Inbox notice, then nothing more.
- Chain: `escalation_chain` setting, else `chains.kanban_escalation` in the root `model-fleet-policy.yaml`, else the card profile's `fallback_providers`. Per-profile exclusions with `escalation_exclude_profiles`.
- A card whose route anyone changed in the last 5 minutes is left alone, and only runs started after the latest change count, so a switch by the local supervisor or a person resets the streak.
- `plugin.yaml` declares a `config_schema` for every setting (including `max_releases`, `rate_limit_streak` and `notices`), so Hermes' plugin settings form and the Advanced Inbox settings section show them.

## 1.2.0

- Look up Advanced Inbox only from the active profile's own plugin directory; no root-home fallback.
- Read `max_releases` and `rate_limit_streak` from plugin settings. Keep the former environment variables as deprecated fallbacks.
