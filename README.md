![Hermes Advanced Plugins](assets/suite-banner.png)

# Hermes Advanced Plugins

Six plugins in this repo, plus [Advanced GitHub](https://github.com/catduckgnaf/hermes-advanced-github) and [Advanced Drive](https://github.com/catduckgnaf/advanced-drive) in their own. They cover the checks I kept doing by hand. Install the ones you need. They extend stock [Hermes Agent](https://github.com/NousResearch/hermes-agent) without patching it.

The same pages, kept in sync from the plugin READMEs, are at <https://catduckgnaf.github.io/hermes-advanced-docs/>.

| Plugin | The problem |
| --- | --- |
| [Advanced Kanban](advanced-kanban/) | A card has to wait for CI, a review, a merge or a time. The same card parks itself and comes back with the result. |
| [Advanced Clarify](advanced-clarify/) | A worker has a question and nobody is in the chat. You get one message with buttons, and the answer goes back to whoever asked. |
| [Advanced Review](advanced-skill-review/) | An agent wants to change a skill or a memory. You see what would change, and why, before you approve it. The plugin id is `advanced-skill-review`. |
| [Advanced Cron](advanced-cron/) | A scheduled job failed and nobody noticed. You get one notice: rerun it, fix it, snooze it or acknowledge it. |
| [Advanced Inbox](advanced-inbox/) | Questions and notices end up in too many chats. One page in Hermes Desktop lists them, and you can answer from there. |
| [Advanced Compression](advanced-compression/) | Compaction is slow, or keeps a reply that is not a summary. A local model writes it, and it is checked before Hermes keeps it. |
| [Advanced GitHub](https://github.com/catduckgnaf/hermes-advanced-github) | The GitHub bell is a second inbox. Notifications and open pull requests get their own page in Hermes Desktop. |
| [Advanced Drive](https://github.com/catduckgnaf/advanced-drive) | The agent can read your folders. You can browse them from Hermes, read-only until you say otherwise. |

![Advanced Inbox sample data: the page title, category tabs, and actions on a skill proposal](assets/advanced-inbox-sample.png)

*Sample data, not a live install. [The full capture](advanced-inbox/assets/advanced-inbox-all.png).*

## Install

Kanban, Clarify, Review, Cron and Compression need Hermes 0.23.5 or newer. Inbox, GitHub and Drive need Hermes 1.0 or newer. Inbox, GitHub and Drive are pages in Hermes Desktop.

```bash
hermes plugins install advanced-kanban --enable
```

Swap in the plugin name. All eight are in the [Hermes plugin catalog](https://github.com/NousResearch/hermes-agent/tree/main/plugin-catalog). A catalog install is the commit a Nous maintainer reviewed, which can be older than the git repo. `hermes plugins update <name>` moves it to the next reviewed pin. `hermes plugins list` shows which source you have.

To follow this repository instead of the catalog pin:

```bash
hermes plugins install 'catduckgnaf/hermes-advanced-plugins#advanced-kanban' --enable
```

GitHub and Drive have their own repos: `catduckgnaf/hermes-advanced-github` and `catduckgnaf/advanced-drive`. Each plugin's README says which profiles to enable and whether to restart the gateway.

Read that plugin's disclosure before you enable it. Some of them shell out, write under the Hermes home, or call Hermes internals that can change between releases.

For maintainers: catalog users get a release only when a pull request on `hermes-agent` moves that entry's pin. The Catalog bump workflow writes the pull request with `tools/catalog_entries.py`. Catalog validate runs `hermes plugins validate` on every pull request here.

[Advanced Delegation](https://github.com/NousResearch/hermes-official-plugins/tree/main/advanced-delegation) was the design example, not a dependency. Maintained by catduck, not Nous Research. [MIT](LICENSE).
