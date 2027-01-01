# Settings

All optional, in the gateway profile's `config.yaml` under `plugins.entries.advanced-clarify.settings`. This plugin's `plugin.yaml` does not declare a `config_schema`, so these are not a generated settings form. They are still read from that config block.

| Setting | Default | Meaning |
| --- | --- | --- |
| `chat_id` | Telegram home channel, else the single `owner_ids` user | Where questions are sent. With no home channel and not exactly one owner, Telegram is not sent and the log says `no target chat`. |
| `owner_ids` | empty | Telegram user ids allowed to answer. This is the only allowlist. `allow_from` does not grant it. Empty, or a list containing `*`, refuses everyone. |
| `poll_seconds` | `20` | Delivery loop interval. |
| `shared_inbox` | `false` | Share questions under the root Hermes home. Every participating plugin profile must opt in. Host scripts also set `ADVANCED_CLARIFY_SHARED_INBOX=1`. |
| `checks` | empty | `{key glob: shell command}`. Exit 0 resolves the matching open item. The only place commands come from. The first matching glob wins. |
| `check_every` | `10m` | How often each check command runs. Also accepts seconds, `90m`, `2h`, `1d`, `1w`. |
| `deliver` | `auto` | New questions go to Telegram unless [Advanced Inbox](../../advanced-inbox/) is in use (opened in Hermes Desktop in the last 14 days). `telegram` always. `inbox` never. `always` and `both` mean `telegram`. `never` means `inbox`. Messages already sent are still edited. |

`ADVANCED_CLARIFY_DIR` overrides the data directory. Tests use it.

## Migration

If an earlier install used Telegram `allow_from` to authorize answers, copy the intended owner ids into `owner_ids` in the gateway profile. Questions that were stored in the root shared directory stay available when `shared_inbox: true` is set in every participating profile. Otherwise each profile uses its own `plugin-data/advanced-clarify` directory. Host scripts that used the shared spool also set `ADVANCED_CLARIFY_SHARED_INBOX=1`.

From 1.1.5, `check` in `runbooks.yaml` is ignored. Move each command into `checks` in the gateway profile's settings, keyed by the same glob.
