# Commands and seams

Part of [Advanced Inbox](../README.md).

From any script, without starting Hermes (stdlib only):

```bash
INBOX="python3 $HOME/.hermes/plugins/advanced-inbox/inbox_spool.py"
$INBOX notify --route inbox --section custom --level success --key cleanup:weekly --title "Weekly cleanup" "Removed 3 duplicates.\\nKept 12 messages for review."
```

Custom reports always stay in the Inbox, regardless of route, and preserve line breaks. For alert notices, use `--section alerts`.

It prints what is left for the caller: `inbox` (done), `telegram` (send it yourself, as before) or `inbox+telegram`. `hermes advanced-inbox notify` takes the same arguments.

The notice goes to the Inbox of the profile in `HERMES_HOME` (the root home without it). Under a Python without Hermes, the script reads `shared_inbox` from that profile's `config.yaml` itself. It knows the indented form Hermes writes (`shared_inbox: true`); with another YAML spelling, such as `{shared_inbox: true}` or `yes`, it posts to the profile's own Inbox, so use `hermes advanced-inbox notify` there.

| Command | What it does |
| --- | --- |
| `hermes advanced-inbox notify [--route auto\|inbox\|telegram\|both] [--section S] [--level info\|success\|warning\|error] [--key K] [--card C] [--board B] [--title T] [--actions JSON] "text"` | Post a notice (sections: clarify, skill-review, cron, kanban, alerts, custom). `--actions` is a JSON list of up to 4 `{"id", "label", "args"}` actions (skill-review, cron and kanban only); `"kind": "chat"` makes one a chat action; `args` are flat short values, never a command |
| `hermes advanced-inbox fix KEY ACTION_ID` | Run one of a notice's fix actions (ids are in `list --json`) |
| `hermes advanced-inbox inbox-active` | Exit 0 when a Desktop window opened the Inbox in the last 14 days |
| `hermes advanced-inbox list [--all] [--json] [--unread] [--level L] [--wait-released]` | Notices and questions, as the page shows them; `--unread` and `--level` are the page filter |
| `/advanced-inbox-review` (in a chat) | Review all for every waiting item, in that chat. Its reply lists the items (up to 30). Needs **Show Review all** on and `plugins.entries.advanced-inbox.allow_gateway_injection: true` in that profile's `config.yaml`; refuses messaging chats |
| `python3 <plugin dir>/inbox_spool.py notify\|inbox-active ...` | The same without Hermes start-up |
| `python3 <plugin dir>/inbox_spool.py read --key KEY [--key KEY]` | Mark notices read once what they were about is settled |
| `python3 <plugin dir>/inbox_spool.py clear --observed KEY COUNT LAST_SEEN [--observed KEY COUNT LAST_SEEN]` | Clear only the notice version previously read by the caller; a newer repeat stays active |

The page's **Settings** button shows pop-ups and this profile's storage and Clarify state; **Edit in Settings** opens Hermes' own form (Settings ▸ Plugins ▸ Advanced Inbox), where `shared_inbox` is a switch. `ADVANCED_INBOX_DIR` overrides the data directory (tests use it). The plugin setting `shared_inbox` defaults to `false`; profiles must opt in individually to use the root shared Inbox.

### Actions from a plugin

A plugin behind a section (`advanced-skill-review`, `advanced-cron`, `advanced-kanban`) can put up to four actions on its notices. It sets `INBOX_FIX = 1`, offers `inbox_ready()` and `inbox_bind(ctx)` so a copy loaded by the Inbox gets its settings, and implements one or both seams:

| Action | On the notice | Seam in the plugin | Answer |
| --- | --- | --- | --- |
| Fix (default) | `{"id": "retry", "label": "Retry", "args": {...}}` | `inbox_fix(key, action_id, args)` | `{"ok", "message", "done"}` |
| Chat | `{"id": "review", "label": "Review now", "kind": "chat", "args": {...}}` | `inbox_chat(key, action_id, args)` | `{"ok": True, "prompt": "Review the listed items...", "profile": "garden"}` or `{"ok": False, "message": "..."}` |

A chat action opens a new chat in `profile` and submits `prompt` there as a normal agent turn. `profile` is optional: the notice's own is used, else the active one. The prompt is a non-empty string, capped at 16,000 characters. The Inbox asks for it when the button is clicked; a prompt or command stored on the notice or sent by the page is ignored. Older plugins that return a slash command are not submitted, because a command that waits for an answer can block the Desktop connection. The notice itself does not change.

## Settings for every Advanced plugin

The page's **Settings** panel (and Settings ▸ Plugins ▸ Advanced Inbox) also lists **Advanced plugins in this profile**: one section for each `advanced-*` plugin that is enabled in the active profile and installed in its `plugins/` folder, such as Advanced Kanban, Advanced Review, Advanced GitHub, Advanced Drive or Advanced Vault. A plugin that is not installed and enabled gets no section and no install prompt. Installing, enabling or removing a plugin changes the list without any change to this plugin.

- **From each plugin's own definition.** The fields are built by Hermes' own reader (`hermes_cli.plugins_settings.plugin_settings_fields`) from the plugin's `config_schema` in `plugin.yaml` (or `plugin.json`). It is the same reader behind Settings ▸ Plugins and `hermes plugins config <name>`. Advanced Inbox keeps no copy of any plugin's field list. A plugin with no `config_schema` shows "This plugin declares no settings."
- **Secrets.** A `type: secret` field shows only **Set** or **Not set**, and the `.env` name it lives under. The backend never returns, logs or posts a credential value. A field whose name looks like a credential (token, secret, password, api key) is masked the same way even if its schema forgot `type: secret`.
- **Editing.** Read only. **Edit** opens Hermes' own settings form for that plugin, which validates every value and stores secrets in `.env`. Advanced Inbox never writes another plugin's config or any credential.
- **Per profile.** Values are the active profile's, like the rest of the Inbox.

## Hiding the built-in Inbox

Hermes' own Inbox (finished scheduled jobs) and this Inbox sit side by side in the sidebar. Advanced Inbox leaves the built-in row shown by default; choose *Hidden* under Settings ▸ Plugins ▸ Advanced Inbox to hide it, using the supported `sidebarNav.prefs` contribution (`SIDEBAR_NAV_PREFS_AREA`). It lists only the `inbox` row and nothing else; on a host that does not know that row id the contribution is a no-op. The built-in page stays reachable at `/inbox`. Your explicit *Hidden* or *Shown* choice is kept in `ctx.storage`, including when you update the plugin. Advanced Cron incident, recovery, copy, and redirect notices may appear in this Inbox's Cron section when Advanced Cron is installed; ordinary finished scheduled-job results appear only in Hermes' own Inbox. Disabling Advanced Inbox removes its sidebar preference. The plugin setting `show_wait_released` defaults to `false` (successful Wait released notices hidden); it is read from the active profile's config.
