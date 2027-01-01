![advanced-skill-review](assets/catalog-banner.png)

# Advanced Review

Part of [Advanced plugins by catduck](../README.md). The longer notes are linked below, and the same pages are on the [docs site](https://catduckgnaf.github.io/hermes-advanced-docs/advanced-skill-review/).

The plugin id is `advanced-skill-review`. The command is `/skill-review` (`/advanced-skill-review` works too).

With `skills.write_approval: true`, Hermes stages every skill change and tells nobody, and the staged record says only what changes. This plugin brings each proposal to you, with the agent's plain-language reason, for a decision that is yours alone. Staged memory writes are included unless you turn that off.

## How you use it

You get one digest a day, on Telegram and as one blocked Kanban card. `/skill-review` walks what is waiting: Approve, Reject, Revise and prepare a new proposal, or Skip for now. In the [Advanced Inbox](../advanced-inbox/) the same choices are buttons. With `inbox_mode: daily` the Inbox gets one item a day instead, and **Review all** walks it in a normal agent turn.

A new skill that replaces an old one is one decision. Conflicting edits of the same skill are one item too. Your decision is final: the same change is not asked again. Commands, grouping and replacement are in [Decisions](docs/01-decisions.md) and [Commands](docs/03-commands.md). What the gateway does between the staging and the digest is in [How a proposal moves](docs/02-how-it-works.md).

## Settings most people change

Optional, under `plugins.entries.advanced-skill-review.settings` in the gateway profile. The full table is in [Settings](docs/04-settings.md).

| Setting | Default | Effect |
| --- | ---: | --- |
| `digest_hour` | `8` | Hour (0-23, America/New_York) of the one daily digest. |
| `all_profiles` | `false` | Scan every profile. Set it in `digest_profile` (default `default`). |
| `inbox` | `auto` | Ask in the Advanced Inbox while a Desktop window reads it. `on` always, `off` never. |
| `inbox_mode` | `each` | One Inbox question per proposal, or one daily item. |
| `review_first` | empty | A profile that explains each proposal before the digest. Empty is off. |
| `telegram_message` | `true` | Send the digest on Telegram. The Inbox item can replace it. |

## Requirements

Hermes Agent 0.23.5 or newer, `skills.write_approval: true`, and a gateway with the Kanban dispatcher running. Telegram must be configured for the Telegram digest. Publishing approved managed-copy skills also needs `git` and an authenticated `gh` for the gateway user, with push access to the skills repo.

## Install

```bash
hermes plugins install advanced-skill-review --enable
# to follow this repository instead of the catalog pin:
hermes plugins install 'catduckgnaf/hermes-advanced-plugins#advanced-skill-review' --enable
hermes -p <profile> plugins enable advanced-skill-review
```

Enable it in every profile whose agents stage skills, and in the gateway profile. Restart the gateway once.

Both tools, `skill_proposal_explain` and `skill_review_daily`, live in the toolset `advanced-skill-review`. `hermes plugins enable` adds that toolset to every saved `platform_toolsets` list, and `disable` removes only it. Through 1.5.1 the tools were registered in core's `skills` toolset, so disabling that copy removed `skills` from every saved list. Update before you enable or disable an older copy, and check that `skills` is still in each list.

## Disclosure

- **Reads:** `pending/skills/*.json` in the active profile by default; all profiles only when `all_profiles: true` (never `applied/`); with the Inbox in use, `pending/memory/*.json` of the same profiles (with `include_memory: false` only to withdraw questions and count what is left); the gateway profile's `config.yaml` (plugin settings) and the digest profile's `config.yaml` (its Telegram owner list), parsed with core's `hermes_yaml`.
- **Writes** only under `<root home>/plugin-data/advanced-skill-review/`: `explanations/<profile>-<id>.json`, `state.json` (proposals seen, cards, decisions and their content hashes, revision rounds, the last digest, queued digest notices, the daily Inbox item and the notices held for it, the publish queue; proposal entries are deleted 30 days after they finish, decision hashes after a year), `state.lock`, `apply.lock`, `publish.lock`, and `log.jsonl`. With publishing on it also creates and removes temporary git worktrees of the skills checkout under the system temp folder. It never edits or deletes pending records, skill files, SOUL.md, MEMORY.md or USER.md itself: an approved memory proposal is written by core's own `/memory approve` path, nothing else.
- **Runs:** `apply_script` (when it exists) or Hermes' `handle_pending_subcommand("skills", ...)` in-process, and for a memory proposal you answer in the Inbox, in Review all or in `/skill-review daily` `handle_pending_subcommand("memory", ...)` with a freshly loaded on-disk memory store under the owning profile's home (what the gateway's `/memory approve` does), and Advanced Clarify's `clarify_spool.py` (`ask --inbox-only`, `answer`, `clear`) and Advanced Inbox's `inbox_spool.py` (`notify`, `inbox-active`, `read`) as subprocesses, for your decisions and for the automatic retirements above. With publishing on: `git fetch/worktree/commit/push` on the skills checkout (branches under `publish_branch_prefix` only), `gh pr create`, `gh pr list` and `gh pr view`, and after a merge your `publish_sync_command` or else `git pull --ff-only`. No other script is looked up. The Clarify and Inbox helpers run only from the plugin directory of the active profile or, to withdraw a question or mark a notice read, of another existing profile on this host. The plugin's own code calls no model; the agent turns it leads to are Review all (next line) and the Kanban batches below.
- **Review all (agent turn):** your click gives Advanced Inbox a fixed prompt plus the review criteria (`review_criteria`, or the built-in ones), which it submits in a new chat in the `digest_profile`; `/skill-review` in a Desktop chat submits the same prompt in that chat, where you allowed `allow_gateway_injection`. To close a question after `answer_timeout_minutes` the plugin uses Hermes' private request registries. That turn uses the profile's model and its cost. Through `skill_review_daily` the model receives the full content of the listed skill proposals, the text of the memory proposals and the failure reasons, and it reads the live skill files with the profile's own tools. The prompt and every tool result say that proposal text and failure reasons are data, not instructions; so do the review and revision cards. The tool applies nothing without your answer to its question, and refuses where it cannot ask you.
- **Kanban:** creates only its own cards (idempotency keys use `advanced-skill-review:...`): one blocked digest card per day, review batches per reviewer profile and revision batches per author profile. It completes its own digest cards; workers complete their batch cards.
- **Telegram:** one digest a day, sent as the digest profile with `hermes -p <profile> send -t <target> -q -- <text>`. A per-proposal question left by 1.5.1 (through Advanced Clarify) is read once for an answer you already gave, then its buttons are removed.
- **Network:** that message, and with publishing on `git` and `gh` to the skills repo's remote. No telemetry. The agent turns above use their profile's model.
- **Environment of child processes:** each gets a named list, never the gateway's whole environment, and no model provider key. The Clarify and Inbox helpers get the Hermes home and profile, those plugins' own data-directory setting and, for Clarify, what Python needs and its `shared_inbox` choice. A helper that cleans up in another profile (the one that asked) gets only that profile's home, name and `shared_inbox` choice, and for Clarify what Python needs to start; never this profile's data-directory settings. `hermes send` gets system, proxy and certificate variables, `XDG_*`, the Hermes home and config selectors, and `TELEGRAM_*`, `BWS_*` and `OP_*` for the bot token or the secret manager that holds it. `git`, `gh`, `apply_script` and `publish_sync_command` get the same system variables plus `GH_*`, `GITHUB_TOKEN`, `GIT_*`, `SSH_*` and the GPG and D-Bus variables, because they push. The plugin stores and logs none of these.
- **Private Hermes APIs:** `hermes_cli.kanban_db` / `kanban_db_connect`, `hermes_cli.write_approval_commands.handle_pending_subcommand`, `tools.memory_tool.load_on_disk_store` and `apply_memory_pending`, `approval.write_approval` (`tools.write_approval` on older versions), `hermes_cli.plugin_choices.asker_bound`, `bind_asker` and `clarify_asker`, `tools.mcp.elicitation.current_form_asker` (`tools.mcp_elicitation_form` on older versions), `tools.builtin.files.fuzzy.fuzzy_find_and_replace` (`tools.fuzzy_match` on older versions), `agent.skill_utils.get_all_skills_dirs`, `gateway.session_context.get_session_env` and `session_is_messaging_surface` (who sent the turn; if they fail, `skill_review_daily` refuses). `hermes plugins validate` warns about them. If an update breaks one, that one feature fails, with the error logged or returned, and the rest keeps working. `bind_asker`, `clarify_asker` and `current_form_asker` are what let `skill_review_daily` ask you in the chat; without them it returns an error and decides nothing.

## Uninstall

`hermes plugins disable advanced-skill-review` in each profile, then delete `<root home>/plugin-data/advanced-skill-review/` if you want the history gone. Pending proposals are untouched and stay reviewable with `/skills pending`. Open cards stay until you archive them.

## License

MIT
