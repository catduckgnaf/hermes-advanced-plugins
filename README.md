# Advanced plugins by catduckgnaf

A card finished its work but still needed CI. I'd come back later and find it waiting for me to wake it up. I had similar gaps when a worker needed an answer, a skill change needed my review, or a scheduled job failed while I was away from its bot chat.

I thought these would be simple things. There are genuinely great tools for Hermes that tackle bigger workflows, but some bundled more than I needed. I wanted a few small additions I could choose separately, while keeping stock [Hermes Agent](https://github.com/NousResearch/hermes-agent).

I modeled the approach after [Advanced Delegation](https://github.com/NousResearch/hermes-official-plugins/tree/main/advanced-delegation): extend the parts of Hermes that already work rather than replace them. Advanced Delegation is a design model, not a dependency of these plugins. This repository is maintained by catduck, not Nous Research.

## Cards that wait for CI

With [Advanced Kanban](advanced-kanban/), the worker calls `kanban_wait_then` for the PR's CI, describing what the next worker should do for a pass or failure. The plugin creates a `WAIT:` gate and a follow-up card. When the checks finish or the deadline passes, the gateway closes the gate with the outcome; stock Kanban can then start the follow-up after its other dependencies are satisfied. It can also wait for an Actions run, a review, a merge, or a time. GitHub checks use the gateway user's authenticated `gh` CLI, read-only.

## Questions while I'm away

A scheduled backup can fail while I'm away. A plain message may tell me something went wrong, but not what decision the script needs, and the same alert can arrive again tomorrow.

[Advanced Clarify](advanced-clarify/) lets a script ask with a stable key such as `backup:nightly`, a reason, and choices. The gateway can send a Telegram question; repeats update the same message, and an answer is available to the script. A Kanban worker can ask through `clarify_later` and have its card unblocked when an owner answers. `/clarify-review` also walks open questions in chat. Delivery requires a configured Telegram gateway; scripts can use the included spool helper without starting Hermes.

![Demo backup question explaining the failed attempts, with retry, fix card, snooze, acknowledge and revise choices](assets/clarify-demo.png)

*Demo rendered from plugin output using synthetic data, not a live Telegram screenshot.*

## Skill changes awaiting review

I'd get a message asking me to type `approve skill 45763`. I had the number, but no idea what the skill did or what I was about to change. Those words and the number are an illustration, not a stock Hermes command or a real proposal ID.

[Advanced Skill Review](advanced-skill-review/) asks the agent to explain a staged proposal in plain words, then sends me one digest a day listing everything waiting, across profiles. In `/skill-review` I see what the skill change does and why, and approve or reject it; that decision is final. The routine checks (already applied, duplicate, no longer applies) are plain code, and no model recommends what I should decide. The explanation depends on the agent providing it; if none is supplied, the digest says so.

**Illustrative example:** A backup skill runs scheduled backups. A proposal would make it retry once after a timeout instead of failing immediately, because a temporary connection problem may clear on retry. I can review that reason and change before deciding.

On supported managed-copy setups, the optional publisher can open a PR for an approved change and sync it after the repo merges it. Publishing defaults to `auto` when its prerequisites are detected; set `publish: off` if that is not wanted.

## Failed routines

A routine can fail in a profile whose bot chat I don't regularly open. For example, a weekly report job may fail and leave an incident that I don't notice until the report is missing.

[Advanced Cron](advanced-cron/) scans cron incidents across profiles from the gateway and notifies me. With Advanced Clarify enabled, an incident can offer Rerun, Fix, Snooze and Ack; repeats update the existing message and recovery resolves it. Without Clarify, it sends a plain notice with commands instead. It can also mark a cron run stopped by the tool-loop guardrail as failed, and optionally copy or redirect bot chat output. Those delivery changes are off by default.

![Demo weekly report timeout incident with rerun, fix, snooze, acknowledge and revise choices](assets/cron-demo.png)

*Demo rendered from Advanced Cron and Advanced Clarify output using synthetic data, not a live Telegram screenshot.*

## One place to act

On Hermes 1.0 I wanted all of this off Telegram: one page in the Desktop app where I can answer a question, approve a skill or memory proposal, or read and clear a notice.

![Advanced Inbox](advanced-inbox/assets/advanced-inbox-all.png)

[Advanced Inbox](advanced-inbox/) is that page, with a section per plugin plus one for alerts from my own scripts and watchdogs. Questions are answered through Advanced Clarify's own code, so the result is the same as a Telegram tap. Each plugin's notices go there while I use the Inbox and to Telegram otherwise (`notices: auto`), so nothing is lost on an install without the Desktop app. Hermes' own Inbox, the results of finished scheduled jobs, stays a separate page.

## Install and updates

Kanban, Clarify, Skill Review and Cron require Hermes Agent 0.23.5 or newer; Advanced Inbox requires Hermes Agent and Hermes Desktop 1.0. Install only the plugins you need. For now, install directly from this repository, for example:

```bash
hermes plugins install 'catduckgnaf/hermes-advanced-plugins#advanced-kanban' --enable
```

Replace `advanced-kanban` with `advanced-clarify`, `advanced-skill-review`, `advanced-cron` or `advanced-inbox` for the others. Enable the plugin in each applicable profile and the gateway profile as described in its README; gateway features need a restart. See each plugin's README for prerequisites, settings, disclosures and uninstall instructions. Direct Git installs are not reviewed catalog installs. Use `hermes plugins list` to inspect the installed source and `hermes plugins check-updates` to check for updates without applying them. Run `hermes plugins update <name>` only when you want to apply an update. Older Hermes versions may not support the monorepo source syntax.

The four entries have been [submitted to the Hermes plugin catalog](https://github.com/NousResearch/hermes-agent/pull/162075), but that PR is still open and they are not yet available by catalog name. Once accepted, the catalog is an index in `NousResearch/hermes-agent`, not the source repository: these plugins remain maintained here. The [catalog documentation](https://hermes-agent.nousresearch.com/docs/user-guide/features/plugin-catalog) explains that catalog installs use a reviewed commit pin and `hermes plugins update <name>` follows later reviewed pins, not this repository's latest branch tip. Until then, do not use the bare catalog names to install them.

## Before enabling

These plugins do not patch Hermes core, but some use private Hermes APIs or on-disk formats that may change. They can run commands or send messages in the circumstances described in their individual READMEs. In particular, read the disclosures and publishing settings before enabling Skill Review, and review Clarify's `checks` commands (set only in config) and Cron's optional delivery settings. Advanced Cron can use Advanced Clarify for buttons, and Advanced Inbox shows Clarify's questions when both are installed; each plugin is still independently selectable.

## License

MIT. By catduck.
