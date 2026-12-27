"""The Recent chats panel: what it lists, in which order, and its two saved view choices."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC = (ROOT / "desktop" / "plugin.js").read_text(encoding="utf-8")
HOUR = 3600
needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="node not available")

STUBS = {
    "Codicon": "() => null", "PALETTE_AREA": "'palette'", "PANES_AREA": "'panes'", "profileColor": "() => null",
    "queryClient": "{ invalidateQueries() {} }", "useQuery": "options => globalThis.__useQuery(options)",
    "useValue": "value => value", "host": "globalThis.__host",
}


def chat(cid, ago, **extra):
    return {"id": cid, "title": cid, "profile": "default", "source": "desktop", "ago": ago, **extra}


def run(tmp_path, rows, live=(), messages=None, saved=None, interact=False, live_fails=False):
    names = re.search(r"import\s*\{([^}]*)\}\s*from\s*'@hermes/plugin-sdk'", SRC).group(1).split(",")
    (tmp_path / "sdk.mjs").write_text("\n".join(f"export const {n.strip()} = {STUBS[n.strip()]}" for n in names))
    (tmp_path / "react.mjs").write_text("export const useSyncExternalStore = (subscribe, read) => read()")
    (tmp_path / "jsx.mjs").write_text("export const jsx = (type, props) => ({ type, props }); export const jsxs = jsx")
    (tmp_path / "plugin.mjs").write_text(
        SRC.replace("'@hermes/plugin-sdk'", "'./sdk.mjs'").replace("from 'react'", "from './react.mjs'")
        .replace("'react/jsx-runtime'", "'./jsx.mjs'"), encoding="utf-8")
    shutil.copy(ROOT / "tests" / "panel_harness.mjs", tmp_path / "run.mjs")
    (tmp_path / "input.json").write_text(json.dumps({
        "rows": rows, "live": list(live), "messages": messages or {}, "saved": saved or {}, "interact": interact,
        "liveFails": live_fails}))
    done = subprocess.run(["node", "run.mjs"], cwd=tmp_path, text=True, encoding="utf-8", capture_output=True, timeout=60)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout.strip().splitlines()[-1])


def test_version_is_the_same_everywhere():
    version = re.search(r"^version: (\S+)$", (ROOT / "plugin.yaml").read_text(encoding="utf-8"), re.M).group(1)
    assert re.search(r"^## (\S+)$", (ROOT / "CHANGELOG.md").read_text(encoding="utf-8"), re.M).group(1) == version
    assert f"Version {version} " in (ROOT / "README.md").read_text(encoding="utf-8")


@needs_node
def test_chats_older_than_24_hours_are_left_out_unless_live(tmp_path):
    rows = [chat("inside", 24 * HOUR - 120), chat("outside", 24 * HOUR + 120),
            chat("old-working", 90 * HOUR), chat("old-waiting", 200 * HOUR)]
    live = [{"session_key": "old-working", "status": "working"}, {"session_key": "old-waiting", "status": "waiting"}]
    assert run(tmp_path, rows, live)["first"]["titles"] == ["old-waiting", "old-working", "inside"]


@needs_node
def test_waiting_then_working_then_newest(tmp_path):
    rows = [chat("idle-old", 5 * HOUR), chat("idle-new", 10), chat("working-old", 4 * HOUR), chat("working-new", 60),
            chat("waiting-old", 3 * HOUR), chat("waiting-new", 2 * HOUR, _lineage_root_id="root")]
    live = [{"session_key": "working-old", "status": "streaming"}, {"session_key": "working-new", "status": "starting"},
            {"session_key": "waiting-old", "status": "waiting"}, {"session_key": "root", "status": "waiting"}]
    first = run(tmp_path, rows, live)["first"]
    assert first["titles"] == ["waiting-new", "waiting-old", "working-new", "working-old", "idle-new", "idle-old"]
    assert first["states"] == ["waiting"] * 2 + ["working"] * 2 + ["idle"] * 2


@needs_node
def test_background_sources_are_excluded_even_when_live(tmp_path):
    excluded = ["acp", "cron", "kanban", "oneshot", "subagent", "tool"]
    rows = [chat(source, 10, source=source) for source in excluded] + [chat("hidden", 10, hidden=True), chat("mine", 20)]
    out = run(tmp_path, rows, [{"session_key": source, "status": "waiting"} for source in excluded])
    assert out["first"]["titles"] == ["mine"]
    query = out["listRequest"]["query"]
    assert query["exclude_sources"].split(",") == excluded
    assert (query["profile"], query["order"], query["archived"]) == ("all", "recent", "exclude")
    assert out["listRequest"]["connectionId"] == "conn"


@needs_node
def test_list_still_loads_when_live_states_do_not(tmp_path):
    first = run(tmp_path, [chat("a", 10), chat("old", 30 * HOUR)], live_fails=True)["first"]
    assert first["titles"] == ["a"] and first["states"] == ["idle"]


@needs_node
def test_empty_list_says_so(tmp_path):
    assert run(tmp_path, [chat("old", 30 * HOUR)])["first"]["notes"] == ["No chats in the last 24 hours."]


@needs_node
def test_view_choices_and_buttons(tmp_path):
    messages = {
        "a": [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "**Done.** See [the PR](http://x.test)"},
              {"role": "tool", "content": "raw output"}, {"role": "assistant", "content": ""}],
        "b": [{"role": "user", "content": "<memory-context>noise</memory-context>please fix it"}],
    }
    out = run(tmp_path, [chat("a", 10, profile="work"), chat("b", 20)], messages=messages, interact=True)
    first = out["first"]
    assert out["id"] == "advanced-sidebar"
    assert out["commands"] == ["advanced-sidebar.refresh", "advanced-sidebar.inbox", "advanced-sidebar.chats-panel"]
    assert first["heading"].startswith("Recent chats")

    # Inbox view: off by default and reads no messages until it is on.
    assert first["snippets"] == [] and first["messageReads"] == 0
    assert out["inboxOn"]["snippets"] == ["Done. See the PR", "You: please fix it"]
    assert out["inboxOn"]["messageReads"] == 2 and out["inboxOn"]["saved"]["inbox"] is True
    assert out["inboxOff"]["snippets"] == [] and out["inboxOff"]["saved"]["inbox"] is False

    # Built-in Chats panel: visible until hidden, remembered, and back when the plugin is turned off.
    assert first["chatsHidden"] is False and first["chatsPressed"] is True and "hideChats" not in first["saved"]
    assert out["hidden"]["chatsHidden"] is True and out["hidden"]["chatsPressed"] is False
    assert out["hidden"]["saved"]["hideChats"] is True
    assert out["restarted"]["chatsHidden"] is True
    assert out["shown"]["chatsHidden"] is False and out["shown"]["saved"]["hideChats"] is False
    assert out["hiddenAfterDispose"] is False

    assert out["opened"] == [["a", "work"]] and out["created"] == 1


@needs_node
def test_saved_inbox_view_is_used_at_start(tmp_path):
    out = run(tmp_path, [chat("a", 10)], messages={"a": [{"role": "assistant", "content": "ready"}]}, saved={"inbox": True})
    assert out["first"]["snippets"] == ["ready"]


def test_chats_panel_is_hidden_only_below_recent_chats():
    """Every rule that touches the app's own panel needs the user's choice and the stacked layout."""
    rules = [line for line in SRC.splitlines() if ".portal-sidebar" in line and "{" in line]
    assert len(rules) == 2
    for rule in rules:
        assert rule.startswith("html[data-advanced-sidebar-hide-chats] [data-tree-split].flex-col>div:has(")
        assert "~" in rule
