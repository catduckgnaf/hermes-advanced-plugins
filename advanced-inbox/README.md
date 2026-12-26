![advanced-inbox](assets/catalog-banner.png)

# Advanced Inbox

Part of [Advanced plugins by catduckgnaf](../README.md).

One page in Hermes Desktop for everything the advanced plugins used to send to Telegram, and a place to act on it, not just read it. It sits right under Kanban in the sidebar as **Advanced Inbox** (route `/advanced-inbox`). Hermes' own **Inbox**, the results of finished scheduled jobs, is a separate page.

![Advanced Inbox, all sections](assets/advanced-inbox-all.png)

![Advanced Inbox, Skills & memory](assets/advanced-inbox-skills.png)

*Sample data.*

## How it works

- **Sections.** One per source, each with its unread count: **Questions** ([Advanced Clarify](../advanced-clarify/)), **Skills & memory** ([Advanced Skill Review](../advanced-skill-review/)), **Cron** ([Advanced Cron](../advanced-cron/)), **Kanban** ([Advanced Kanban](../advanced-kanban/)), **Alerts** (host scripts and watchdogs) and **Custom** (reports catduck asked to receive, Inbox only). **Waiting** shows what still needs you or is unread; **All** adds the rest.
- **Filter.** Beside the sections, **Everything**, **Unread** (unread items and open questions) or **Errors** (notices at level `error`) narrows the list, combined with the section (Cron + Errors). With a filter on, each section's count is what the filter keeps there. The page remembers the last choice. The sidebar count and pop-ups never change with it. Under **Errors** the bulk buttons are hidden, because they work on the whole section.
- **Questions** come from Advanced Clarify and are answered here with the same choices as the Telegram message: the options (recommended first), Snooze 1d, Revise (typed in the page) and Clear (an Ack). The answer runs Clarify's own code, exactly as a Telegram tap: a Telegram message is edited, a Kanban worker's card gets its comment and unblock. Skill and memory proposals arrive this way: approve or reject them here. Without Advanced Clarify the Inbox shows notices only.
- **Notices** are news with nothing to answer: a cron job recovered, a skill change was published, a Kanban wait released, a watchdog alert. Each has a key, so the same event again updates one notice (and makes it unread) instead of adding another. Read, unread and clear them one at a time, or **Mark all read** and **Clear read** per section. Notices cleared, or read, more than 30 days ago are dropped; a hidden successful Wait released notice goes 30 days after it was last posted, read or not.
- **Fix actions.** A notice can carry fix actions, shown as buttons (for example **Retry** and **Reject proposal** on an Advanced Skill Review "Approve failed" error). A button runs the fix in the plugin that posted the notice, through its `inbox_fix` seam, the same way a Question is answered through Advanced Clarify's seam. The page sends only the action's id; the arguments stay with the stored notice, and the plugin checks them again. When the fix is done, the notice becomes a success with a note saying what was done. While the plugin is still working (a retry applies in the background) it shows as info, and the plugin posts the outcome under the same key. A failed fix stays an error with the new message and its buttons. One click fixes one notice; there are no bulk fixes. Only Skills & memory, Cron and Kanban notices can carry actions, because a plugin stands behind those sections, and that plugin must be enabled in the active profile. Today Advanced Skill Review offers them.
- **Open chat in <profile>.** One click on any notice that is not cleared opens a new chat in the profile it came from, or in `default` when it names none or the app cannot reach it, with the request as a draft. Nothing is sent until you send it. On a connection without a `default` profile, the active one is used.
- **Review all** (off by default; turn on **Show Review all** in the plugin settings). A button beside **Mark all read** opens a chat about what the page shows: the section and filter, with the number of items. The agent reads the items, gives a short summary, then asks one question at a time with its recommendation first. You can clear, mark read or leave an item, run one of its fix actions, start **Work on it** in its own profile, or answer an Advanced Clarify question; finished notices can be cleared together. The question comes from the plugin's own tool, and only your answer to it changes anything: no answer leaves the item alone, and an item that changed meanwhile is shown again. On **Skills & memory** it opens the daily review of [Advanced Skill Review](../advanced-skill-review/), in that review's own profile, and proposals are never decided any other way. The chat uses the model of the profile it opens in (**Review all opens in**; the active profile by default, and another one must share this Inbox).

  ![Review all beside Mark all read, sample data](assets/review-all-wide.png)

- **Work on it.** Every notice that is not cleared has this button. It opens a small form with optional instructions and a profile: the notice's own when the app can reach it, else `default`.
  - **Run in background** starts a detached session in that profile. No chat opens and the page stays where it is. The notice shows **Working**, **Finished**, **Failed** or **Cancelled**, with **Cancel**, **Retry** and **Open result**. There is one run per notice and repeat count: a double click, a second window or a reload never starts a second one. When the notice is posted again, a new run is allowed.
  - **Open in new chat** opens a chat in that profile with the same request as a draft. Nothing is sent until you send it.
  - The request asks the agent to diagnose, fix, verify and then report briefly, under that profile's own rules and approvals. **Finished** means the run ended, not that the problem is fixed. Read the result and clear the notice yourself; it is never cleared for you.
  - The background run needs a gateway with durable admission. Without it nothing is started, and the form says so and offers the new chat.
- **JSON notices.** A notice whose text is one JSON object or list is shown as labeled lines. **Show raw text** switches to the original.
- **Wait released notices.** A Kanban wait that released normally is hidden by default: it is not listed, not counted as unread and raises no badge or pop-up. Timeouts, spent release budgets and errors always show. Turn on **Show successful Wait released notices** (`show_wait_released`, Settings ▸ Plugins ▸ Advanced Inbox, or `hermes plugins config advanced-inbox`) to list them again. The setting only filters the view: the notice stays in the store, so nothing is lost, and the page footer says how many are hidden. **Show them here**, under the list, lists them for this visit of the page only (and lets Mark all read reach them) without changing the setting; `hermes advanced-inbox list --wait-released` does the same in a terminal.
- **Where notices go.** Each plugin has a `notices` setting. `auto` (the default) sends a notice here while a Desktop window has opened the Inbox in the last 14 days, and to Telegram otherwise, so an install without the Desktop app keeps its Telegram messages. `inbox`, `telegram` and `both` force it. Advanced Clarify's `deliver` setting does the same for questions.
- **In the app:** opening an item marks it read; the sidebar row shows the unread count; Kanban cards whose worker waits on an open question get a **Needs you** badge; optional pop-ups (Settings ▸ Plugins ▸ Advanced Inbox: off, *Needs you* (the default) or everything) as native notifications while you are away from Hermes, when the app's own *Plugin notifications* switch is on.

## Install

```bash
hermes plugins install catduckgnaf/hermes-advanced-plugins#advanced-inbox --enable
```

Enable it in the profile that runs the gateway and restart the gateway once: the backend (`dashboard/plugin_api.py`) mounts at start-up. On Hermes 1.0 a gateway serving several profiles loads a profile's dashboard plugins from that profile's own `plugins.enabled`, so install and enable it in every profile you point Desktop at as well (`hermes -p <profile> plugins install 'catduckgnaf/hermes-advanced-plugins#advanced-inbox' --enable`, or link the root copy into the profile's `plugins/` and `hermes -p <profile> plugins enable advanced-inbox`). Each profile has its own Inbox by default, stored under that profile's `plugin-data/advanced-inbox/`. Set `shared_inbox: true` in Advanced Inbox's plugin settings in each participating profile to opt into the root shared Inbox. Advanced Clarify questions appear only when Advanced Clarify is enabled in the active profile. The page is the package's `desktop/plugin.js`. With Desktop on the same machine, the app copies it from the installed package; with Desktop connected to a remote host, install the Desktop half on the machine running the app (**Hermes Market → Plugins → Install from Git**, this repository, Desktop target checked). Like every unified package, the Desktop half ships switched off: turn on **Advanced Inbox** under Plugins. Needs Hermes Agent and Hermes Desktop 1.0 or newer.

## Post a notice

From any script, without starting Hermes (stdlib only):

```bash
INBOX="python3 $HOME/.hermes/plugins/advanced-inbox/inbox_spool.py"
$INBOX notify --route inbox --section custom --level success --key cleanup:weekly --title "Weekly cleanup" "Removed 3 duplicates.\\nKept 12 messages for review."
```

Custom reports always stay in the Inbox, regardless of route, and preserve line breaks. For alert notices, use `--section alerts`.

It prints what is left for the caller: `inbox` (done), `telegram` (send it yourself, as before) or `inbox+telegram`. `hermes advanced-inbox notify` takes the same arguments.

| Command | What it does |
| --- | --- |
| `hermes advanced-inbox notify [--route auto\|inbox\|telegram\|both] [--section S] [--level info\|success\|warning\|error] [--key K] [--card C] [--board B] [--title T] [--actions JSON] "text"` | Post a notice (sections: clarify, skill-review, cron, kanban, alerts, custom). `--actions` is a JSON list of up to 4 `{"id", "label", "args"}` actions (skill-review, cron and kanban only); `"kind": "chat"` makes one a chat action; `args` are flat short values, never a command |
| `hermes advanced-inbox fix KEY ACTION_ID` | Run one of a notice's fix actions (ids are in `list --json`) |
| `hermes advanced-inbox inbox-active` | Exit 0 when a Desktop window opened the Inbox in the last 14 days |
| `hermes advanced-inbox list [--all] [--json] [--unread] [--level L] [--wait-released]` | Notices and questions, as the page shows them; `--unread` and `--level` are the page filter |
| `python3 <plugin dir>/inbox_spool.py notify\|inbox-active ...` | The same without Hermes start-up |
| `python3 <plugin dir>/inbox_spool.py read --key KEY [--key KEY]` | Mark notices read once what they were about is settled |

The page's **Settings** button shows pop-ups and this profile's storage and Clarify state; **Edit in Settings** opens Hermes' own form (Settings ▸ Plugins ▸ Advanced Inbox), where `shared_inbox` is a switch. `ADVANCED_INBOX_DIR` overrides the data directory (tests use it). The plugin setting `shared_inbox` defaults to `false`; profiles must opt in individually to use the root shared Inbox.

### Actions from a plugin

A plugin behind a section (`advanced-skill-review`, `advanced-cron`, `advanced-kanban`) can put up to four actions on its notices. It sets `INBOX_FIX = 1`, offers `inbox_ready()` and `inbox_bind(ctx)` so a copy loaded by the Inbox gets its settings, and implements one or both seams:

| Action | On the notice | Seam in the plugin | Answer |
| --- | --- | --- | --- |
| Fix (default) | `{"id": "retry", "label": "Retry", "args": {...}}` | `inbox_fix(key, action_id, args)` | `{"ok", "message", "done"}` |
| Chat | `{"id": "review", "label": "Review now", "kind": "chat", "args": {...}}` | `inbox_chat(key, action_id, args)` | `{"ok": True, "prompt": "Review the listed items...", "profile": "garden"}` or `{"ok": False, "message": "..."}` |

A chat action opens a new chat in `profile` and submits `prompt` there as a normal agent turn. `profile` is optional: the notice's own is used, else the active one. The prompt is a non-empty string, capped at 16,000 characters. The Inbox asks for it when the button is clicked; a prompt or command stored on the notice or sent by the page is ignored. Older plugins that return a slash command are not submitted, because a command that waits for an answer can block the Desktop connection. The notice itself does not change.

## Settings for every Advanced plugin

The page's **Settings** panel (and Settings ▸ Plugins ▸ Advanced Inbox) also lists **Advanced plugins in this profile**: one section for each `advanced-*` plugin that is enabled in the active profile and installed in its `plugins/` folder, such as Advanced Kanban, Advanced Skill Review, Advanced GitHub, Advanced Drive or Advanced Vault. A plugin that is not installed and enabled gets no section and no install prompt. Installing, enabling or removing a plugin changes the list without any change to this plugin.

- **From each plugin's own definition.** The fields are built by Hermes' own reader (`hermes_cli.plugins_settings.plugin_settings_fields`) from the plugin's `config_schema` in `plugin.yaml` (or `plugin.json`). It is the same reader behind Settings ▸ Plugins and `hermes plugins config <name>`. Advanced Inbox keeps no copy of any plugin's field list. A plugin with no `config_schema` shows "This plugin declares no settings."
- **Secrets.** A `type: secret` field shows only **Set** or **Not set**, and the `.env` name it lives under. The backend never returns, logs or posts a credential value. A field whose name looks like a credential (token, secret, password, api key) is masked the same way even if its schema forgot `type: secret`.
- **Editing.** Read only. **Edit** opens Hermes' own settings form for that plugin, which validates every value and stores secrets in `.env`. Advanced Inbox never writes another plugin's config or any credential.
- **Per profile.** Values are the active profile's, like the rest of the Inbox.

## Hiding the built-in Inbox

Hermes' own Inbox (finished scheduled jobs) and this Inbox sit side by side in the sidebar. Advanced Inbox leaves the built-in row shown by default; choose *Hidden* under Settings ▸ Plugins ▸ Advanced Inbox to hide it, using the supported `sidebarNav.prefs` contribution (`SIDEBAR_NAV_PREFS_AREA`). It lists only the `inbox` row and nothing else; on a host that does not know that row id the contribution is a no-op. The built-in page stays reachable at `/inbox`. Your explicit *Hidden* or *Shown* choice is kept in `ctx.storage`, including when you update the plugin. Advanced Cron incident, recovery, copy, and redirect notices may appear in this Inbox's Cron section when Advanced Cron is installed; ordinary finished scheduled-job results appear only in Hermes' own Inbox. Disabling Advanced Inbox removes its sidebar preference. The plugin setting `show_wait_released` defaults to `false` (successful Wait released notices hidden); it is read from the active profile's config.

## Disclosure

- **Agent runs:** Work on it can start an agent session in the profile you choose, and a chat action can submit a normal-turn prompt in a new chat. **These use that profile's model (and its cost), tools and permissions**, under its own approval rules. Nothing starts on its own: each run needs your click. The notice's text, title, key and related ids are sent to that model, quoted and marked as untrusted data, with file and URL references in it disabled. Quoting lowers the risk of instructions hidden in a notice; it does not remove it, so read a notice from an outside source before you hand it over.
- **Files written:** `<active profile home>/plugin-data/advanced-inbox/inbox.db` (+ `-wal`/`-shm`): notices (with their fix actions and the last fix note), read and cleared times, when a Desktop window last opened the page, and the section and filter of each Review all opened in the last 30 days. `fix-locks/` in the same folder holds one empty lock file per notice whose fix was run, named by a hash of its key. `runs.db` in the same folder holds one record per background run: the notice's key and count, profile, state, a short reason, session and request ids, and the instructions you typed (a Retry repeats them). It never holds the notice text, the request, the agent's output or a credential, and finished runs are dropped after 30 days. With `shared_inbox: true`, the root home's Inbox is used. Nothing else, and never SOUL.md, MEMORY.md, USER.md or core files.
- **Backend:** `GET /api/plugins/advanced-inbox/items` (optional `unread` and `level` filter, and `wait_released` to also list hidden successful Wait released notices for that request), `GET /settings` (read only: whether this profile shares the root Inbox and whether Clarify is enabled), `GET /plugins-settings` (read only: the settings of each enabled, installed `advanced-*` plugin, from its own `config_schema` through Hermes' reader; secret fields say set or not set only), `POST /act` (answer, snooze, revise, clear, read or unread one item, or `fix` with one of a notice's fix action ids) and `POST /bulk` (mark a section read, clear its read notices). For Work on it: `POST /work-prompt` (the draft for a new chat; records nothing), `POST /run-start` (open a run and return its request), `POST /run-report` and `POST /run-cancel` (how a run is going), `POST /run-claim` (a window takes a run chosen in a Review all chat, once), `POST /review-all` (the profile and prompt for the section and filter shown) and `POST /chat-action` (ask the source plugin for its normal-turn prompt). All are inside Hermes' authenticated dashboard mount. A run the gateway accepted is shown as over only when Hermes' own session store says so (read only, through `open_persistence_reader`), or after six hours without an answer. Questions are changed only through Advanced Clarify's seam (`inbox_questions`, `inbox_answer`, `inbox_mark`), the same code as a Telegram tap. When Clarify is not loaded in this process, the backend loads its installed copy only if `advanced-clarify` is enabled in the active profile; it never loads another profile's or the root home's copy. A fix action runs only in the plugin behind the notice's section (Skills & memory: `advanced-skill-review`; Cron: `advanced-cron`; Kanban: `advanced-kanban`), through its `inbox_fix` seam, and only when that plugin is enabled and installed in the active profile. The backend uses the live copy, else loads the installed one and gives it its own plugin settings (`inbox_bind`). Questions are never answered and fixes never run in bulk. After a change it broadcasts `plugin.advanced-inbox.inbox.changed` to connected Desktop windows (no payload).
- **Tool:** `inbox_review`, in its own `advanced-inbox` toolset and offered only while **Show Review all** is on. Every call needs the id of a review you opened with the button, and covers only the section and filter recorded for it. `list` and `show` read those items; `ask` puts one question to the owner through the chat's own question form and applies only what he picks, through the same code as the page's buttons. Notice text is returned as untrusted data. Without a way to ask, it changes nothing.
- **Hooks:** one, `on_kanban_dispatch_tick` (at most every 30 s): drops old notices and broadcasts when they changed.
- **Desktop page (`desktop/plugin.js`):** imports only `@hermes/plugin-sdk`, `react` and `react/jsx-runtime`; talks to its own backend through `ctx.rest` and, for Work on it, to the chosen profile's gateway through `host.requestProfile` (`runtime.describe`, `session.create`, `prompt.submit`, `prompt.receipt`, `prompt.cancel`; when the profile shares the window's connection, `runtime.describe` and a one-row `session.list`, whose result is not used, go through `host.getGateway`), always on your click, to start a run you chose in a Review all chat, or to follow a run you started; opens a chat only for **Open chat in <profile>**, **Open in new chat**, **Review all**, a chat action or **Open result** (`host.newChat`, `host.composer`, `host.openSession`); registers one page, one sidebar row, one sidebar-nav preference hiding only the built-in `inbox` row, one palette command, one settings page and one Kanban card badge. It polls its backend once a minute for the unread count and pop-ups, shows native notifications through `ctx.os.notify` only as the pop-up setting allows, and keeps four preferences (pop-ups, last section, last filter, whether the built-in Inbox row is hidden) in `ctx.storage`. It writes no files.
- **Commands run:** none of its own. A fix action runs the posting plugin's own code in this process, which does what that plugin's README discloses (Advanced Skill Review: its apply path). The plugin itself makes **no network** or model calls and has no telemetry; agent runs happen in Hermes, as described above. No credential is read into a response, log or notice: for the Settings list, Hermes' reader checks only whether each secret field has a value. Notices never carry a command (actions are an id and arguments that the posting plugin interprets), and this plugin never sends Telegram messages; the plugin posting a notice sends its own when the route says so.

## Uninstall

`hermes plugins disable advanced-inbox`, switch its Desktop half off under Plugins, and delete `<root>/plugin-data/advanced-inbox/` if you do not want the history. The other plugins fall back to Telegram (`notices: auto`) and Clarify questions to Telegram (`deliver: auto`).

## License

MIT
