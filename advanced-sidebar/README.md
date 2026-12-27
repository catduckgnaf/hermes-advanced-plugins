![advanced-sidebar](assets/catalog-banner.png)

# Advanced Sidebar

Part of [Advanced plugins by catduckgnaf](../README.md).

Extra panels for the Hermes Desktop sidebar. Version 0.1.0 has one: **Recent chats**, a single list of what is going on across every profile, so you don't have to open each agent to find the chat that is waiting on you.

## How it works

- **What is listed.** Chats active in the last 24 hours, from every profile, plus older ones that are still working or waiting on an answer. Each row shows the title, the profile and how long ago it was active. Click one to open it in its own profile.
- **Order.** Waiting on an answer first (amber dot), then working (pulsing blue dot), then everything else. Newest first inside each group.
- **What is left out.** Runs you did not start as a chat: cron, Kanban, one-shot, subagent, tool and ACP sessions. Hidden and archived chats and chats with no messages are left out too.
- **Inbox view.** Off by default. The **Inbox view** button shows the latest message under each chat, skipping tool calls and tool output. A chat is read again only when it has new activity.
- **Chats panel.** The list button in the header hides or shows Hermes' built-in Chats panel. It stays visible until you hide it.
- **New chat.** The plus button starts a chat.
- **Refresh.** The list updates every 15 seconds.

The Ctrl+K palette has three commands: **Refresh recent chats**, **Recent chats: toggle inbox view** and **Recent chats: show or hide the Chats panel**. The two view choices are saved on the computer you make them on and are not synced.

## Install

```bash
hermes plugins install 'catduckgnaf/hermes-advanced-plugins#advanced-sidebar' --enable
```

The panel is the package's `desktop/plugin.js`. With Desktop on the same machine, the app copies it from the installed package. With Desktop connected to a remote host, install the Desktop half on the machine running the app (**Hermes Market → Plugins → Install from Git**, this repository, Desktop target checked). Like every unified package, the Desktop half ships switched off: turn on **Advanced Sidebar** under Plugins.

Needs Hermes Agent and Hermes Desktop 1.0 or newer. It is not in the Nous plugin catalog.

## Limitations

- **Hiding the Chats panel depends on the app's own markup.** The plugin API has no way to hide that panel, so this uses CSS that matches the app's `portal-sidebar` class and `data-tree-split` attribute. A Desktop update that renames them can bring the panel back. Nothing else in the plugin depends on them.
- **It hides that panel only when Recent chats is stacked directly above it**, in the same column, which is where it starts. Move Recent chats somewhere else and the Chats panel stays visible, so you always have a sidebar.
- The list is built from the 60 most recently active chats. An older chat past that is not listed, even if it is working or waiting.
- Working and waiting come from the gateway the window is connected to. If that call fails, the list still loads, without those states.

## Disclosure

- **What it reads:** chat titles, previews, profiles and activity times from your own gateway and, in inbox view, the latest messages of the listed chats (up to 12 each, to find the newest one with text). They are shown in the panel and are not stored or sent anywhere else.
- **How it reads them:** it calls the app's `window.hermesDesktop.api` bridge directly, for `GET /api/profiles/sessions` and `GET /api/sessions/<id>/messages`. The plugin SDK's own list call sorts by creation date and cannot exclude sources, so it cannot build this list. The bridge is not limited to one profile, and this plugin makes only those two read requests with it. Working and waiting states come from `session.active_list` through the SDK.
- **What it changes:** no chats. It opens a chat or starts a new one only when you click.
- **Files written:** none. Two choices (`inbox`, `hideChats`) are kept in the plugin's Desktop storage.
- **Agent half:** registers nothing. No tools, hooks, commands, model calls, telemetry or requests to other services.

## Uninstall

Switch **Advanced Sidebar** off under Plugins, then `hermes plugins disable advanced-sidebar`. Switching it off also brings the Chats panel back.

## License

MIT
