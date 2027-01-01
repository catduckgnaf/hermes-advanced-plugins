# Scripts

The message text stays. Add a stable key. Repeats then edit one message, and the explanation lives in the runbook.

```bash
# before
hermes send -t telegram "Nightly backup failed: checksum mismatch, nothing new was kept."
# after
hermes clarify ask --key backup:nightly "Nightly backup failed: checksum mismatch, nothing new was kept."
# when the script sees it is fine again
hermes clarify clear --key backup:nightly
# read the owner's answer later (exit 0 answered, 1 not yet, 2 unknown key)
if choice=$(hermes clarify answer --key repo-pull:local-changes); then echo "owner chose: $choice"; fi
```

```python
import subprocess
subprocess.run(["hermes", "clarify", "ask", "--key", "repo-pull:local-changes",
                "--option", "Commit them", "--option", "Discard them",
                "Daily repo pull stopped: clone has local changes."], check=False, timeout=60)
```

`ask` and `clear` never contact the gateway or Telegram, but `hermes clarify` still pays the Hermes CLI startup (several seconds; about 12 seconds was measured on a busy host). Scripts that ask often can use the fast path: `clarify_spool.py` ships with the plugin, is stdlib only, imports nothing from Hermes, and writes the same spool file through the plugin's own `core.py`. Same arguments, output and exit codes as `hermes clarify ask|clear|answer`. It returns in about 0.1 seconds.

```bash
CLARIFY="python3 $HOME/.hermes/plugins/advanced-clarify/clarify_spool.py"
$CLARIFY ask --key backup:nightly --why "No new copy was kept." "Nightly backup failed: checksum mismatch."
$CLARIFY clear --key backup:nightly
if choice=$($CLARIFY answer --key repo-pull:local-changes); then
  case "$choice" in
    revise:*) echo "owner wants something else: ${choice#revise: }" ;;
    *)        echo "owner chose: $choice" ;;
  esac
fi
```

It also runs as `PYTHONPATH=<plugin dir> python3 -m clarify_spool ...`. It uses `ADVANCED_CLARIFY_DIR` when that is set, otherwise the active profile's `plugin-data/advanced-clarify` directory under `HERMES_HOME` (or `~/.hermes`). Host scripts opt into the shared root inbox with `ADVANCED_CLARIFY_SHARED_INBOX=1`, in addition to `shared_inbox: true` on each plugin profile.

## Development

From a checkout of this repository, with Hermes Agent on `PYTHONPATH`:

```bash
cd advanced-clarify
python -m pytest -q
```
