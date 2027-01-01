# Settings

Set these under `plugins.entries.advanced-kanban.settings` in each profile (the Hermes plugin settings form writes the same place). The gateway profile's settings drive the gateway pass: waits, backoff, escalation and notices. `delegation_endings` follows the profile that is actually in the turn.

| Setting | Default | Effect |
| --- | ---: | --- |
| `max_releases` | `4` | Wait releases per card per 24 hours. `0` disables the limit. |
| `rate_limit_streak` | `3` | Consecutive rate-limited runs before backoff. `0` disables backoff. |
| `notices` | `auto` | Advanced Inbox route: `auto`, `inbox` or `off`. |
| `delegation_endings` | `true` | Check how a turn ends after `delegate_task`. See [Delegation endings](02-delegation-endings.md). |
| `verify_card_assignee` | `default` | Profile that gets verify cards. |
| `verify_card_profiles` | `[]` | Other profiles a Blocked sentence may send its verify card to, when that profile exists and the sentence names it. |
| `loop_runs` | `0` | Finished runs in 24 hours on one route before the loop guard switches or stops the card. `0` disables it. |
| `loop_switch_pinned` | `false` | Let the loop guard replace a model a person chose. When false, a pinned card stops at the limit. |
| `model_escalation` | `true` | Switch a card's model after repeated unfinished runs. |
| `escalation_threshold` | `2` | Counted runs in a row on one route before switching. `0` disables escalation. |
| `escalation_chain` | `[]` | Routes to try, as `[{"provider": "your-provider", "model": "your-model"}]`. Empty uses the fleet policy chain, then the profile's `fallback_providers`. |
| `escalate_pinned_models` | `false` | Also replace a model that a person or another tool set on the card. |
| `escalation_exclude_profiles` | `[]` | Assignee profiles whose cards are never escalated, for example `["ops"]`. |

## Environment fallbacks

These are read only when the setting is unset. The plugin treats them as a deprecated fallback. The other settings have no environment variable.

| Variable | Setting |
| --- | --- |
| `HERMES_ADVANCED_KANBAN_MAX_RELEASES` | `max_releases` |
| `HERMES_ADVANCED_KANBAN_RATE_LIMIT_STREAK` | `rate_limit_streak` |
| `HERMES_ADVANCED_KANBAN_MODEL_ESCALATION` | `model_escalation` (`0` turns it off) |
| `HERMES_ADVANCED_KANBAN_ESCALATION_THRESHOLD` | `escalation_threshold` |
| `HERMES_ADVANCED_KANBAN_ESCALATION_CHAIN` | `escalation_chain` (JSON, or `provider:model,provider:model`) |
| `HERMES_ADVANCED_KANBAN_ESCALATION_EXCLUDE` | `escalation_exclude_profiles` (comma list) |
| `HERMES_ADVANCED_KANBAN_LOOP_RUNS` | `loop_runs` |

`delegation_endings`, `notices`, `verify_card_assignee`, `verify_card_profiles`, `loop_switch_pinned` and `escalate_pinned_models` are settings only.
