![advanced-inbox](assets/catalog-banner.png)

# Advanced Inbox

Part of [Advanced plugins by catduck](../README.md). The longer notes are linked below, and the same pages are on the [docs site](https://catduckgnaf.github.io/hermes-advanced-docs/advanced-inbox/).

One page in Hermes Desktop for what the other advanced plugins used to send to Telegram, and a place to act on it. It sits under Kanban in the sidebar as **Advanced Inbox** (route `/advanced-inbox`). Hermes' own **Inbox**, the results of finished scheduled jobs, is a separate page. Advanced Cron incident, recovery, copy, and redirect notices may appear in this Inbox's Cron section when Advanced Cron is installed; ordinary finished scheduled-job results appear only in Hermes' own Inbox.

![Advanced Inbox with Questions, Skills and memory, Cron, Kanban, Alerts and Custom, plus Work on it on a sample notice. Sample data, not a live install.](assets/advanced-inbox-all.png)

## How you use it

Open the page. **Questions** are answered here with the same choices as the Telegram message, including skill and memory proposals. **Notices** are news: mark them read, snooze them, clear them, or hand one to a Kanban card with **Work on it**.

A notice that still has a fix button counts as **Needs you** until you use that button or clear the notice. Marking it read does not take it out of Needs you, and **Clear read** does not drop it. A notice with only an Open chat button does not count.

**Review all** is off until you turn on **Show Review all**. The page, the buttons and Review all are in [The page](docs/01-the-page.md). Posting a notice from a script, and the fix and chat seams, are in [Commands](docs/02-commands.md).

## Settings most people change

In the active profile, under `plugins.entries.advanced-inbox.settings`, or Settings ▸ Plugins ▸ Advanced Inbox. Pop-ups are a separate switch on that form: off, *Needs you* (the default) or everything.

| Setting | Default | Effect |
| --- | ---: | --- |
| `show_wait_released` | `false` | List a Kanban wait that released normally. Timeouts, spent budgets and errors always show. |
| `review_all_button` | `false` | **Review all** on the page, the `inbox_review` tool, and `/advanced-inbox-review`. |
| `review_profile` | empty | Profile the Review all chat opens in. Empty uses the active profile. |
| `shared_inbox` | `false` | One Inbox under the root home. Every participating profile opts in. |

## Requirements

Hermes Agent and Hermes Desktop 1.0 or newer. `plugin.yaml` requires Hermes `>=1.0.0`.

## Install

```bash
hermes plugins install advanced-inbox --enable
# to follow this repository instead of the catalog pin:
hermes plugins install 'catduckgnaf/hermes-advanced-plugins#advanced-inbox' --enable
```

Enable it in the profile that runs the gateway and restart the gateway once. The page is served from that process. On Hermes 1.0 a gateway that serves several profiles loads each profile's dashboard plugins from that profile's own `plugins.enabled`, so enable it in every profile you point Desktop at. Each profile has its own Inbox unless `shared_inbox` is on. Questions appear only when [Advanced Clarify](../advanced-clarify/) is enabled in the active profile.

With Desktop on the same machine, the app copies `desktop/plugin.js` from the installed package. With Desktop connected to a remote host, install the Desktop half on the machine running the app (Hermes Market → Plugins → Install from Git, this repository, Desktop target checked). The Desktop half ships switched off: turn on **Advanced Inbox** under Plugins.

## Disclosure

- **Agent runs:** Work on it can make a Kanban card, or comment on one that is open, which the Kanban dispatcher gives to an agent in the profile you choose, and a chat action can submit a normal-turn prompt in a new chat. **These use that profile's model (and its cost), tools and permissions**, under its own approval rules. Nothing starts on its own: each card needs your click, or your answer in a Review all chat. The card holds the notice and your instructions, so whoever can read the board can read them. The notice's text, title, key and related ids are sent to that model, quoted and marked as untrusted data, with file and URL references in it disabled. Quoting lowers the risk of instructions hidden in a notice; it does not remove it, so read a notice from an outside source before you hand it over.
- **Files written:** `<active profile home>/plugin-data/advanced-inbox/inbox.db` (+ `-wal`/`-shm`): notices (with their fix actions and the last fix note), read and cleared times, when a Desktop window last opened the page, and the section and filter of each Review all opened in the last 30 days. `fix-locks/` in the same folder holds one empty lock file per notice whose fix was run, named by a hash of its key. `runs.db` in the same folder links each notice and count to its Kanban card: the notice's key, the card's id, board and profile, and a hash of your instructions, dropped after 30 days once the card is closed (an open card keeps its link). It also keeps the background runs of 0.4.8 and older (profile, state, a short reason, session and request ids, connection id and the instructions typed then). It never holds the notice text, a result or a credential. `cards.lock` is an empty lock file. A card or comment is written to the Hermes Kanban board through Hermes' own code, only when you ask for it. With `shared_inbox: true`, the root home's Inbox is used. Nothing else, and never SOUL.md, MEMORY.md, USER.md or core files.
- **Backend:** `GET /api/plugins/advanced-inbox/items` (optional `unread` and `level` filter, and `wait_released` to also list hidden successful Wait released notices for that request), `GET /settings` (read only: whether this profile shares the root Inbox and whether Clarify is enabled), `GET /plugins-settings` (read only: the settings of each enabled, installed `advanced-*` plugin, from its own `config_schema` through Hermes' reader; secret fields say set or not set only), `POST /act` (answer, snooze, revise, clear, read or unread one item, or `fix` with one of a notice's fix action ids) and `POST /bulk` (mark a section read, clear its read notices). For Work on it: `POST /work-prompt` (the draft for one notice; records and sends nothing), `POST /work-many` (build one ordered draft from selected notice identities; never accepts notice text or a prompt, and returns only each notice's key, count and first-seen time beside the draft), `POST /work-read` (mark the exact notice read after its chat opens; never clears it), `POST /run-start` (make or use the notice's Kanban card and return it), `POST /run-report` and `POST /run-cancel` (only for background runs of 0.4.8 and older), `POST /review-all` (the profile and prompt for the section and filter shown) and `POST /chat-action` (ask the source plugin for its normal-turn prompt). All are inside Hermes' authenticated dashboard mount. Such a run is shown as over only when Hermes' own session store says so (read only, through `open_persistence_reader`), or after six hours without an answer. Questions are changed only through Advanced Clarify's seam (`inbox_questions`, `inbox_answer`, `inbox_mark`), the same code as a Telegram tap. When Clarify is not loaded in this process, the backend loads its installed copy only if `advanced-clarify` is enabled in the active profile; it never loads another profile's or the root home's copy. A fix action runs only in the plugin behind the notice's section (Skills & memory: `advanced-skill-review`; Cron: `advanced-cron`; Kanban: `advanced-kanban`), through its `inbox_fix` seam, and only when that plugin is enabled and installed in the active profile. The backend uses the live copy, else loads the installed one and gives it its own plugin settings (`inbox_bind`). Questions are never answered and fixes never run in bulk. After a change it broadcasts `plugin.advanced-inbox.inbox.changed` to connected Desktop windows (no payload).
- **Tool:** `inbox_review`, in its own `advanced-inbox` toolset and offered only while **Show Review all** is on, which every call checks again. It refuses every messaging chat (Telegram, Discord and the like), and any turn whose origin Hermes cannot tell. A review is not tied to the chat it was opened for. Every call needs the id of a review you opened with the button or `/advanced-inbox-review`, and covers only the section and filter recorded for it. `list` and `show` read those items; `ask` puts one question to the owner through the chat's own question form and applies only what he picks, through the same code as the page's buttons. Notice text is returned as untrusted data. Without a way to ask, it changes nothing.
- **Hermes functions it imports**, some of them not public API, so a Hermes update can break the feature that uses them: `hermes_cli.plugin_choices` (`ask_choice`, `asker_bound`, `bind_asker`, `clarify_asker`) and `current_form_asker` from `tools.mcp.elicitation` (`tools.mcp_elicitation_form` on older versions) to ask you in a Review all chat (without them nothing changes); `gateway.session_context.session_is_messaging_surface` to refuse messaging chats (if it fails, `inbox_review` refuses); `hermes_constants` (`get_hermes_home`, `get_default_hermes_root`, and `set_hermes_home_override` with `reset_hermes_home_override` to read another profile's config for one call: the Review all profile's, or the root's Clarify settings); `hermes_cli.kanban_db` (`create_task`, `add_comment`, `list_comments`, `get_task`, `latest_summary`, `get_current_board`, `board_exists`, `read_board_metadata`, `kanban_db_path`), `hermes_cli.kanban_db_connect.connect_closing` and `hermes_cli.profiles.profile_exists` for the cards of Work on it (without them nothing is started); `hermes_cli.config.load_config_readonly`, `hermes_cli.plugins_settings.plugin_settings_fields`, `hermes_cli.plugin_events.broadcast_plugin_event` and `persistence_assembly.open_persistence_reader`.
- **Slash command:** `/advanced-inbox-review` queues the Review all prompt as a turn in the chat you send it in, through Hermes' `inject_message`. **That turn uses the profile's model (and its cost).** Hermes allows it only with `allow_gateway_injection: true` for this plugin, which lets the plugin start turns in that profile's chats; it does so only for this command.
- **Hooks:** one, `on_kanban_dispatch_tick` (at most every 30 s): drops old notices and broadcasts when they changed.
- **Desktop page (`desktop/plugin.js`):** imports only `@hermes/plugin-sdk`, `react` and `react/jsx-runtime`; talks to its own backend through `ctx.rest` and to a profile's gateway through `host.requestProfile`: `session.create` when you click a chat action or **Review all**, and `prompt.receipt` and `prompt.cancel` for a background run of 0.4.8 or older. It starts no background session; opens a chat only for **Open chat in <profile>**, **Open in new chat**, **Review all**, a chat action or **Open result** (`host.newChat`, `host.composer`, `host.openSession`); registers one page, one sidebar row, one sidebar-nav preference hiding only the built-in `inbox` row, one palette command, one settings page and one Kanban card badge. It polls its backend once a minute for the unread count and pop-ups, shows native notifications through `ctx.os.notify` only as the pop-up setting allows, and keeps four preferences (pop-ups, last section, last filter, whether the built-in Inbox row is hidden) in `ctx.storage`. It writes no files.
- **Commands run:** none of its own. A fix action runs the posting plugin's own code in this process, which does what that plugin's README discloses (Advanced Review: its apply path; Advanced Cron: `resolve-unknown`, closing one unknown or queued rerun after you confirm it). The plugin itself makes **no network** or model calls and has no telemetry; agent runs happen in Hermes, as described above. No credential is read into a response, log or notice: for the Settings list, Hermes' reader checks only whether each secret field has a value. Notices never carry a command (actions are an id and arguments that the posting plugin interprets), and this plugin never sends Telegram messages; the plugin posting a notice sends its own when the route says so.

## Uninstall

`hermes plugins disable advanced-inbox`, switch its Desktop half off under Plugins, and delete `plugin-data/advanced-inbox/` in each profile's home that used it (and in the root home, if profiles shared one Inbox) if you do not want the history. The other plugins fall back to Telegram (`notices: auto`) and Clarify questions to Telegram (`deliver: auto`).

## License

MIT
