# Hermes Advanced Plugins

Four small plugins for [Hermes Agent](https://github.com/NousResearch/hermes-agent) that each fill one gap in stock Hermes. Each one does a single job, uses only plugin APIs, and is meant to feel like part of Hermes rather than something bolted on.

| Plugin | What it does |
|---|---|
| [**Advanced Kanban**](advanced-kanban/) | Waits become dependencies. A card that has to wait on CI, a review, a merge or a time hands off to a follow-up card that starts on its own. No card ever parks and nobody has to wake it. |
| [**Advanced Clarify**](advanced-clarify/) | `clarify` for places with no live chat. Kanban workers, cron runs and host scripts can ask you a question with the reason, what's needed and options. You answer from a Telegram button or `/clarify-review`, and repeats update one message instead of piling up. |
| [**Advanced Skill Review**](advanced-skill-review/) | With skill approval on, proposals stop getting buried. Each one says why, what changes and what you need to decide, reaches you once, and `/skill-review` walks you through them. Approved changes to managed skill copies are published to your skills repo as PRs and synced to every profile. |
| [**Advanced Cron**](advanced-cron/) | Nothing a cron job does gets lost in a bot chat. A failed routine reaches you once with Rerun, Fix, Snooze and Ack (through Advanced Clarify when installed), repeats update the same message, and recovery clears it. A run that gives up on a tool loop counts as a failure, not a success. Optionally copies or redirects jobs that deliver to a bot chat. |

## Why I built these

I run Hermes all day across 17 profiles: Kanban workers, cron jobs, a homelab, a law practice, a few small businesses. I wanted to stay on stock Hermes core, so I stopped carrying core patches and kept only what could live in plugins.

Four things kept getting in the way:

- **Cards that parked and never woke up.** Stock Kanban has no timer for scheduled cards, so work waiting on CI or a review just sat there until I noticed.
- **Questions with nowhere to go.** `clarify` is great when I'm in the chat. Everywhere else, workers stalled and scripts sent me plain messages that said something failed but not why, what to do, or whether I'd already seen it.
- **Skill proposals I never saw.** With skill approval on, every proposal waits for me, and nothing tells me it exists. When I did find one, it said "patch" and nothing about why.
- **Failures I never saw.** A routine that failed showed up only in a profile's bot chat. I don't use bot chats, so it sat there.

Each plugin fixes one of those and nothing else. If Hermes core gains the same feature, the plugin should go away.

## Install

From the Hermes plugin catalog, once listed:

```bash
hermes plugins install advanced-kanban
hermes plugins install advanced-clarify
hermes plugins install advanced-skill-review
hermes plugins install advanced-cron
```

From this repo:

```bash
git clone https://github.com/catduckgnaf/hermes-advanced-plugins ~/src/hermes-advanced-plugins
ln -s ~/src/hermes-advanced-plugins/advanced-kanban ~/.hermes/plugins/advanced-kanban
hermes plugins enable advanced-kanban
```

Repeat for each plugin, and enable it in every profile that should use it (`hermes -p <profile> plugins enable <name>`); Advanced Cron only needs the profile that runs the gateway. All four need Hermes 0.23.5 or newer. Each plugin's README covers setup, what it writes, and how to remove it.

## Design rules

- One job per plugin, done well.
- Plugin APIs only. No core patches, no runtime rebinding of core, no edits to `SOUL.md`, `MEMORY.md` or `USER.md`.
- No model calls of their own, no telemetry, no network beyond what is disclosed.
- Everything a plugin writes or runs is listed in its README.

## License

MIT. By catduck.
