# Decisions

Part of [Advanced Review](../README.md).

## Rules it follows

1. **A daily digest, with optional immediate questions.** The daily digest (Telegram, plus one blocked Kanban card) lists proposals waiting for you: the digest profile's own, or every profile's with `all_profiles`. No Telegram message is sent per proposal or during the day unless `review_now` is enabled; then a reviewer-approved proposal can trigger one Clarify question. Failed approvals and published changes remain listed in the next digest. While the Advanced Inbox is in use, questions and notices also appear there (see `inbox`, `inbox_mode` and `notices`).
2. **Your decision is final.** Once you approve or reject a proposal, it is closed for good: never re-proposed, revised, re-reviewed or re-asked, even if it later stops applying. A new proposal with the same content (whitespace ignored) is closed automatically against your decision; a materially different proposal for the same skill reaches you normally.
3. **No model in the routine path.** Discovery, dedupe, the staleness and rebase checks, batching, the digest and recording decisions are plain code. A model runs only where you put it: **Review all** on the daily Inbox item (one agent turn per click, see [One Inbox item a day](02-how-it-works.md#one-inbox-item-a-day)), the optional `review_first` batch (at most once a day), revisions you ask for, and a capped number of automatic ones (a draft that needs concrete corrections or, with `revise_stale` on, one that no longer applies).
4. **Reviewer feedback stays separate.** With `review_first`, the reviewer records the author's proposal separately from a recommendation, what to check, any options, and any concrete corrections. `/skill-review` and `/skill-review list` show both parts. **Revise and prepare a new proposal** sends that feedback to the owning profile; the original is not applied, and you decide the revised proposal. `/skill-review revise <id> <text>` sends your own words instead.
5. **Fixable drafts are fixed first.** When a review has concrete corrections, the proposal goes back to its author before you are asked. The replacement is reviewed again and only then reaches you. A proposal goes back this way once, and a skill at most `max_revision_rounds` times in 7 days, also under another name. After that, or when the request fails, you are asked and told why. A review that arrives after you were asked, or after a digest listed the proposal for you, does not take it back: you decide, and see the corrections. A rejection or a judgment call carries no corrections, so it comes straight to you.

## One decision per target

Pending proposals of one profile that change the same skill, or the same memory entry, are one item everywhere: the Advanced Inbox, `/skill-review`, the digest and the review and revision batches.

- Identical writes count once.
- Changes that combine without losing anything (different lines, additions, a later rewrite that contains the earlier one) are approved together through Hermes' own replay, in the order they were staged.
- Changes that would overwrite each other are one item that needs resolution: **Use #n** keeps that version and everything that combines with it and rejects the rest, or **Reject all**. `approve all` skips it.
- A memory entry is matched by the full entry a write is pinned to, or by the exact text it adds. Unrelated additions stay separate. A batch is never split.
- A new skill and the removal of the skill it replaces are one decision, see below.
- An approval applies only to what was shown. A new change, or an edit of the pending proposal, withdraws the earlier question, and the earlier recommendation is labeled as written for different content. A failed approval whose proposal was edited since cannot be retried.

### Replacing a skill

When a new skill takes over from an old one, the author stages both the new skill and the delete, and names the old skill in `replaces` when explaining the new one. The old skill must exist in the same profile; the same name in another profile is never joined. You then get one question that names both and shows what is added and what is removed:

- **Replace** adds the new skill, checks that it is live, then removes the old one. If adding fails, the removal is not run and stays pending; it is asked again once the new skill is applied or rejected. If removing fails, the new skill stays, the failure says exactly that, and `/skill-review retry <id>` tries the removal again.
- **Add new and keep old** adds the new skill and rejects the removal.
- **Reject both** changes nothing.
- **Skip for now** leaves both pending. **Revise and prepare a new proposal** returns the new skill to its author; the removal waits and is decided with the revision.

Which skills are replaced is part of what you decide: if it changes after you were asked, the answer is refused and you are asked again. If no removal is pending, the question only notes what the new skill is said to replace and offers the usual choices. If another proposal changes the old skill at the same time, the usual conflict choices apply. `approve all` replaces, in the same order.
