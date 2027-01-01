# Delegation endings

A prompt can only ask a session to end its turn honestly. This checks the reply. It watches two things per turn: whether `delegate_task` dispatched a background subagent or returned a result, and whether the turn opened a card (`kanban_create` or `kanban_wait_then`). `delegation_endings: false` turns the whole check off.

The plugin holds the "still running" fact itself. It does not decide that from the reply's wording, and it does not edit a reply that already has a line starting with `Waiting:` or `**Waiting:**`.

## Waiting

While a subagent this turn just dispatched is still running, one line is added under the reply:

```text
**Waiting:** 1 delegated task still running. This is not done until the result arrives here.
```

The count matches the number still running. Nothing else in the reply is changed.

## Blocked, and one verify card

A verify card is opened only when all of these are true:

- This turn is the reply to a subagent result that already came back.
- This turn did not open a card.
- The last paragraph begins with `**Blocked:**`. A label anywhere else, or the same words without the bold markers, opens nothing.
- The rest of that paragraph matches `verif`, `confirm`, `double-check`, `owner` or `review` (case insensitive). A `**Blocked:**` paragraph that does not match is left alone.

The card goes to `verify_card_assignee` (default `default`). It goes to another profile only when that profile is listed in `verify_card_profiles`, the profile exists on disk, its name is at least 4 characters once punctuation is removed, it is not the profile answering, and that name appears in the Blocked paragraph with punctuation ignored. A listed profile named `notify` matches a sentence that contains those letters once punctuation is removed, such as "notify the owner". A name shorter than 4 characters is never picked this way.

A chat whose platform does not have Kanban turned on, and a delegated subagent, opens no card and keeps its reply. If an allowed card cannot be opened, the reply says so and an error notice goes to the Advanced Inbox (even when `notices` is `auto` and no Desktop window is open). With no Inbox, or with notices off, the reply is the only notice.

The card title starts with `Verify delegated change:`. The body has the reply and the subagent's report, with secrets redacted and PR URLs rewritten as `owner/repo#N`. The calling chat is subscribed to the card, so it hears when that card is done, blocked or in triage. A CLI or cron caller has no chat and is not subscribed.

## Notices the board pass clears

A triage notice is cleared after the card leaves Triage. A wait, loop or escalation notice is cleared after its card is done or archived. A newer repeat stays active. Missing or unreadable cards, another board, `kanban:verify:` notices and notices from other sources are left alone. This runs only when a compatible Advanced Inbox is installed. No helper runs when there is no matching notice.
