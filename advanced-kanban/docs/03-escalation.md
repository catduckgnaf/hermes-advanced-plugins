# Model escalation

A switch can move a card onto another provider, which can change what its runs cost.

A card that keeps coming back unfinished on the same model gets a different model for its next attempt. On each gateway pass the plugin looks at open cards (Ready, Running, Blocked, Todo, Triage). It counts runs that started after the card's latest `model_override_set` event, newest first, and only runs from the last 7 days.

- **Counted:** `crashed`, `timed_out`, `gave_up`, a run with a `worker_lost` event, a run whose summary or error contains "iteration budget exhausted", and a `blocked` run of kind `capability` or `transient`.
- **Ignored, neither counted nor breaking the streak:** `spawn_failed`, `rate_limited` (see [Waits](01-waits.md#rate-limit-backoff)) and `reclaimed`.
- **Ends the streak:** `completed`; a `blocked` run of any other kind, including `needs_input` and `dependency`, and a blocked run with no kind; and any block whose reason matches an approval gate, single-query approval, "not to retry through another route", or a denied command or approval. A `capability` or `transient` block ends the streak too when that gate text is in the reason. A different model cannot answer a question or get past a gate.

At `escalation_threshold` counted runs (default 2) the plugin calls core's `set_model_override` with the first route in the chain whose model the card has not tried. The profile's default model, any earlier override and the current one all count as tried. It comments once with why. Core applies the override at the next spawn, so a run that is already live keeps its model.

When the chain is used up it posts one "model escalation exhausted" comment, and an Inbox notice, and changes nothing. It posts again only after someone changes the route. A card blocked `needs_input`, or assigned to a profile in `escalation_exclude_profiles`, is never touched. Neither is a card whose model a person or another tool chose, unless `escalate_pinned_models` is on. The plugin tells its own switches apart from someone else's by the switch id at the end of its comment, not by the timestamp.

The chain is `escalation_chain` if that list is non-empty, otherwise `chains.kanban_escalation` in the root home's `model-fleet-policy.yaml`, otherwise the card profile's `fallback_providers`.

It skips a card whose route changed in the last 5 minutes, and it only counts runs that started after the latest route change by anyone, so it does not switch twice on the same failures. Another tool that counts runs without looking at a recent `model_override_set` will switch again after this plugin did. Turn one of them off, or make the other skip cards with an Advanced Kanban escalation comment newer than the runs it is judging.

`model_escalation: false`, or `escalation_threshold: 0`, turns escalation off. The loop guard below has its own switch.

## Worker loop guard

`loop_runs` counts finished worker runs in the last 24 hours, since the latest model switch, unblock or triage release (`specified`). A `scheduled` run counts, including waits on CI and review. A plain time wait does not: its run summary starts with `advanced-kanban wait: until `. A rate-limit backoff run does not either. `spawn_failed`, `rate_limited` and `reclaimed` are ignored.

At the limit, the gateway selects the next untried route and records it through core's `set_model_override`. Core uses it on the next spawn and does not interrupt a live run. The limit is evaluated again on the new route. If no route remains, or the card's model was chosen by a person and `loop_switch_pinned` is false, or the assignee is in `escalation_exclude_profiles`, the card is blocked `needs_input`. It gets one loop comment and one Advanced Inbox notice. Unblocking it starts a fresh count.

`loop_switch_pinned` does not change `escalate_pinned_models`. Those are separate. `loop_runs: 0` leaves the loop guard off. It does not turn off failure-streak escalation.
