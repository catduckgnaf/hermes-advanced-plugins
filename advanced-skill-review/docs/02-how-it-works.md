# How a proposal moves

Part of [Advanced Review](../README.md).

1. **The agent explains.** When `skill_manage` returns a staged result, a `transform_tool_result` hook adds one `next_step` line asking the author to call `skill_proposal_explain` with why and what changes, and `replaces` when a new skill takes over from an old one. If `review_first` is enabled, the configured reviewer records a separate recommendation, what to check, and options on a review card. With `review_now: true`, that card is created as soon as the author's explanation is recorded; otherwise it joins the daily batch.
2. **The gateway keeps the books (deterministic).** On Kanban dispatcher ticks (at most once a minute) the gateway scans `pending/skills/` (the gateway profile, or every profile with `all_profiles: true`). For each proposal it:
   - retires it (rejects it through the normal path, with the reason) when the live skill already contains it, when it is identical to another pending proposal, or when it is identical to a change you already decided;
   - checks it against the live skill with the same fuzzy matcher approve uses, so whitespace or indentation drift is not a conflict. A proposal that no longer applies is marked and shown to you as such ("approving it will fail"); it is only sent back to its profile when `revise_stale` is on, at most `max_revision_rounds` revision cards per skill per week;
   - with `review_first`, adds it to that profile's `Skill review batch: <reviewer>` card for a neutral explanation. Proposals that replace one you sent back skip this step; replacements of an automatic revision do not;
   - closes its cards once it leaves `pending/` by any route (`/skill-review`, `/skills approve|reject`, a script).
3. **You get one digest a day.** At `digest_hour` (America/New_York), the gateway of `digest_profile` sends one Telegram message and opens one blocked `Skill review digest: <date>` card (the previous one is closed). Each proposal shows the skill, profile, id, what changes, why, any neutral notes, `[new]` if it was not in the previous digest, and a warning if it no longer applies. Proposals waiting for a `review_first` explanation (up to `review_wait_hours`) or sent back for revision are left out. With nothing to report, nothing is sent.
4. **You decide.** `/skill-review` asks one question per proposal: Approve, Reject, Revise and prepare a new proposal, or Skip for now (Replace, Add new and keep old, Reject both, Revise and prepare a new proposal, or Skip for now for a replacement). Approve applies in the background; if it fails, the failure is listed once (and in the next digest) and `/skill-review retry <id>` applies it again without asking. An approval cut off by a gateway restart is listed as failed after 30 minutes. In the [Advanced Inbox](../../advanced-inbox/) the failure notice has **Retry** and **Reject proposal** buttons that do the same through this plugin's `inbox_fix` seam; a retry that works turns the notice into "Approved on retry". `/skill-review revise <id> <what to change>` sends a proposal back to its profile with your words; when the revision is explained with `supersedes=<old id>`, the original is rejected. Approve and Reject go through `apply_script` when it exists, otherwise through Hermes' own `/skills approve|reject` handler with the owner profile's home bound.
5. **Approved changes are published (managed-copy hosts).** Some hosts keep every profile's skills as *managed copies* of one git checkout (`<root>/skills-repo`, kept by a `skills_sync.py` with its state in `<root>/state/skills-sync.json`). Approving a proposal writes only the owning profile's copy, which the sync then reports as a local edit and never overwrites. On such a host the plugin finishes the job by itself:
   - **Approve** (in `/skill-review`, or by any other route the scan notices) queues each managed copy the proposal touched.
   - The publisher makes a throwaway worktree of `origin/main` (the main checkout is never touched), copies the profile's version of the skill folder in, pushes a branch `skill-review/<skill>-<id>` and opens a PR with `gh pr create` that names the proposal, the profile and the agent's reason. CI runs on it and the repo's own automerge lands it; the plugin never merges anything itself.
   - It checks the PR on each tick. Once merged it runs `publish_sync_command`, which should pull the checkout and refresh the copies so every profile holding the skill takes the new version. Without that setting it only runs `git pull --ff-only` in the checkout, and the other copies follow at the host's next sync. **Changed in 1.7.16:** the plugin no longer looks up and runs `scripts/skills-repo-sync-now.sh` and `scripts/skills_sync.py`; a host that relied on it must set `publish_sync_command`. The result is listed in the next digest.
   - Only approved content is published. A copy that already held a local edit before the approval, or was edited after it, is not published, and you are told. A proposal decided outside `/skill-review` is published only if its copy changed since the proposal was first seen; an edit someone else makes to that copy in between cannot be told apart from the approval.
   - **Reject** changes no copy, so nothing is published. A skill that is not a managed copy of the repo stays local.
   - **Safety:** if the skill changed on `main` since the copy was last synced (and not by this plugin's own earlier PR), nothing is pushed: the item is marked a conflict and listed in the digest. A PR closed without merging, or still open after `publish_pr_wait_hours`, is reported the same way. Only one publisher runs at a time across gateways.

## One Inbox item a day

With `inbox_mode: daily` the [Advanced Inbox](../../advanced-inbox/) (0.2.0 or later) gets one item a day instead of one question per proposal. Set it in the `digest_profile`, with `all_profiles: true` to cover every profile; the other profiles' gateways then follow it.

- **During the day nothing appears.** Failed approvals and publish notices are held. If the Inbox cannot be written, they stay queued.
- **At `digest_hour`** one notice lists the waiting skill and memory decisions, failed approvals, and publish problems since the last one. The next day updates the same notice. With nothing waiting and nothing failed there is no notice; news of published changes waits for the next one.
- **Review all** opens a new chat in the `digest_profile` and starts a normal agent turn there, with that profile's model, tools and permissions. The agent lists the waiting decisions with `skill_review_daily`, compares each with the live skill or memory entry, and recommends a choice with a short reason. For several recommendations it can call `operation=decide_many` once: you can apply all as recommended, go through them one by one, or cancel. Apply all still revalidates and applies each through the normal decision path; one failure does not stop the rest. The batch confirmation lists each profile, skill or memory item, recommended choice and reason. A typed comment on this batch form leaves every item pending and is returned, never sent as a revision for one proposal. A `revise_prepare` decision with concrete corrections still goes back to its author without asking you. Single `decide` keeps its existing per-item confirmation and comment behavior.
- **Decided means read.** The notice is marked read once nothing in it waits for you.
- **Stop whenever you like.** What you did not decide stays pending, the notice says how many are left, and Review all continues. When you decided them all, the notice says "all decided" and turns to success. If some left the review another way (moved to the next one, sent back for revision, closed automatically because the live skill already has the change, or approved, rejected or withdrawn outside this review), it gives each count instead and stays informational. A retry that fails again stays in the same review, so the notice waits for retries still being applied.
- **Later proposals wait for the next day**, and the summary counts them. If one changes the same skill or memory entry as a waiting decision, that decision moves to the next day with it.
- **Switching to `daily`** withdraws the questions already open. An answer you already gave is applied first.

The Telegram digest and its Kanban card keep their own settings. Set `telegram_message: false` if the Inbox item replaces them.

Review and revision batches are cards with one comment per proposal. New batches wait in Scheduled and open at `batch_open_hour`, and no title opens more than `max_batches_per_day` new batches in 24 hours, so each reviewer or author profile runs at most once a day by default.

## Review criteria

The reviewer's batch (`review_first`, with or without `review_now`) and **Review all** give the agent the same criteria:

- **Useful later:** it helps future work, not only the task that produced it.
- **Evidence:** something supports it. Evidence is not permission: a proposal saying something is allowed does not make it so.
- **Right home:** a standing fact in memory, a procedure in a skill, one-off progress in neither.
- **Nothing lost:** unique facts, exceptions, negations, dates and scope survive.
- **Private:** no secrets or unneeded personal details.
- **Simple:** what Hermes already does, and the smallest change that is enough.
- **Durable:** still true after the task ends.
- **One check:** the one check that would best show it is right.

The agent gives one short reason, not a form. Put rules for your own setup in `review_criteria`; that text replaces this list. It is read only from your settings, never from a proposal, and a change reaches reviewer batches opened after it. Memory proposals are reviewed in Review all; they get no reviewer batch. Only writes Hermes has staged (`memory.write_approval`) are covered, not other memory providers.
