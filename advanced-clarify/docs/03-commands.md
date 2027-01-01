# Commands

| Command | What it does |
| --- | --- |
| `hermes clarify ask --key KEY [--title T] [--why W] [--need N] [--option LABEL ...] [--recommended LABEL] [--for-profile PROFILE ...] "text"` | Ask, or repeat, a question |
| `hermes clarify clear --key KEY` | The problem went away: resolve it and edit its message |
| `hermes clarify answer --key KEY` | Print the last answer: a button label, or `revise: <text>` (exit 0 answered, 1 not yet, 2 unknown key) |
| `hermes clarify ask ... --inbox-only` | Ask in the Advanced Inbox only, never on Telegram |
| `python3 <plugin dir>/clarify_spool.py ask\|clear\|answer ...` | The same commands without Hermes startup |
| `hermes clarify list [--all] [--json]` | Show open (or all) questions, and how many are still spooled |
| `/clarify-review` | Walk open questions in chat. In Desktop, list them. |
| `/clarify-review revise KEY text` | Store a revision for an open question |
| `clarify_later` | Tool arguments: `question`, `why`, `options[{label, description}]`, `recommended`, optional `key` and `profiles` |

Questions show their target profiles in the Inbox, on Telegram and on the Kanban comment. Pass `profiles` to `clarify_later`, or repeat `--for-profile` on `hermes clarify ask`. If you omit them, the asking profile is used. `hermes --profile` picks which profile the command runs in, as it does everywhere in Hermes. A question names at most 50 profiles. Option labels are cut at 40 characters, and there are at most 6 options.

## Keys

A key is at most 120 characters. The first character is a letter or digit. The rest may also be `.`, `_`, `:`, `/`, `@` and `-`. `backup:nightly` is a normal key.

`clarify_later` can repeat only a question it asked itself, from the same profile and the same kind of run (chat, cron or Kanban). It refuses the key of any other question. It refuses every key starting with `skill-review:` or `memory-review:`, because Advanced Review acts on those answers. A key the caller chose that starts with `cron:` is also refused when no question exists yet, because Advanced Cron acts on that prefix. Repeating the tool's own existing `cron:` question is allowed. A key the tool generated itself is not refused for the `cron:` prefix.
