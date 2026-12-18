"""The page filter (issue #34): only unread items and open questions, or only notices at one level, combined with
the section, with per-section ``matching`` counts and the same flags on ``hermes advanced-inbox list``."""
import importlib
import json
import sys
from types import SimpleNamespace

import pytest

inbox = sys.modules["advanced_inbox"]  # loaded by conftest.py
core = inbox.core
hub_mod = importlib.import_module("advanced_inbox.hub")


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("ADVANCED_INBOX_DIR", str(tmp_path / "inbox"))
    monkeypatch.setattr(core, "plugin_settings", lambda: {})
    return tmp_path


def post(**ev):
    with core.Store() as st:
        return st.post(ev)


class FakeClarify:
    """Advanced Clarify's seam, reduced to what ``items`` reads: one open, unread question and one read one."""

    def inbox_questions(self, everything):
        return {"items": [
            {"key": "q:open", "type": "question", "section": "clarify", "state": "open", "read": True,
             "needs_you": True, "last_seen": 3.0, "title": "Pick one"},
            {"key": "q:done", "type": "question", "section": "clarify", "state": "answered", "read": True,
             "needs_you": False, "last_seen": 1.0, "title": "Old"},
        ], "spooled": 0, "delivering": True, "telegram": False}


def hub(clarify=None):
    return hub_mod.Hub(clarify=lambda: clarify, broadcast=lambda: None, show_wait_released=False)


def keys(out):
    return sorted(i["key"] for i in out["items"])


@pytest.fixture()
def notices(env):
    post(key="cron:err", section="cron", level="error", title="Job failed")
    post(key="cron:ok", section="cron", level="success", title="Job ok")
    post(key="sr:err", section="skill-review", level="error", title="Approve failed")
    post(key="alert:warn", section="alerts", level="warning", title="Disk 85%")
    with core.Store() as st:
        st.mark_read(["cron:ok", "sr:err"])


def test_no_filter_lists_everything_and_says_so(notices):
    out = hub().items()
    assert keys(out) == ["alert:warn", "cron:err", "cron:ok", "sr:err"]
    assert out["filter"] == {"unread": False, "level": None}
    assert out["matching"] == 4 and out["sections"]["cron"]["matching"] == 2


def test_unread_keeps_unread_notices_and_open_questions(notices):
    out = hub(FakeClarify()).items(view="all", unread=True)
    assert keys(out) == ["alert:warn", "cron:err", "q:open"]  # q:open is read but still open


def test_errors_keeps_only_error_notices_and_no_questions(notices):
    out = hub(FakeClarify()).items(level="error")
    assert keys(out) == ["cron:err", "sr:err"]
    assert all(i["type"] == "notice" and i["level"] == "error" for i in out["items"])


def test_filters_combine(notices):
    assert keys(hub().items(unread=True, level="error")) == ["cron:err"]


def test_section_counts_follow_the_filter_but_unread_counts_do_not(notices):
    plain, errors = hub().items(), hub().items(level="error")
    assert {s: c["matching"] for s, c in errors["sections"].items() if c["matching"]} == \
        {"cron": 1, "skill-review": 1}
    assert errors["matching"] == 2 and errors["sections"]["alerts"]["matching"] == 0
    # The sidebar count and pop-ups read these: a page filter never changes them.
    assert errors["unread"] == plain["unread"] == 2
    assert errors["sections"]["cron"]["unread"] == plain["sections"]["cron"]["unread"] == 1


def test_an_unknown_level_is_ignored(notices):
    out = hub().items(level="loud")
    assert out["filter"]["level"] is None and out["matching"] == 4


def test_matches_is_the_one_rule():
    m = hub_mod.Hub.matches
    assert m({"type": "notice", "read": False, "level": "info"}, unread=True)
    assert not m({"type": "notice", "read": True, "level": "info"}, unread=True)
    assert m({"type": "question", "read": True, "state": "open"}, unread=True)
    assert not m({"type": "question", "read": False, "state": "open"}, level="error")
    assert m({"type": "notice", "read": True, "level": "warning"}, level="warning")


def test_cli_list_takes_unread_and_level(notices, capsys, monkeypatch):
    monkeypatch.setattr(hub_mod, "find_clarify", lambda: None)
    inbox._cli(SimpleNamespace(inbox_cmd="list", all=False, json=True, unread=False, level="error"))
    assert sorted(i["key"] for i in json.loads(capsys.readouterr().out)["items"]) == ["cron:err", "sr:err"]
    inbox._cli(SimpleNamespace(inbox_cmd="list", all=False, json=True, unread=True, level=None))
    assert sorted(i["key"] for i in json.loads(capsys.readouterr().out)["items"]) == ["alert:warn", "cron:err"]


def test_cli_parser_accepts_the_flags():
    import argparse
    parser = argparse.ArgumentParser()
    inbox._cli_setup(parser)
    args = parser.parse_args(["list", "--unread", "--level", "error"])
    assert (args.unread, args.level) == (True, "error")
    with pytest.raises(SystemExit):
        parser.parse_args(["list", "--level", "loud"])


def test_the_backend_route_passes_the_filter(notices, monkeypatch):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    import importlib.util
    from pathlib import Path
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    root = Path(__file__).resolve().parents[1]
    name = "hermes_dashboard_plugin_advanced-inbox"
    spec = importlib.util.spec_from_file_location(name, root / "dashboard" / "plugin_api.py")
    api = importlib.util.module_from_spec(spec)
    sys.modules[name] = api
    spec.loader.exec_module(api)
    monkeypatch.setattr(hub_mod, "find_clarify", lambda: None)
    app = FastAPI()
    app.include_router(api.router, prefix="/x")
    client = TestClient(app)
    assert sorted(i["key"] for i in client.get("/x/items?level=error").json()["items"]) == ["cron:err", "sr:err"]
    assert sorted(i["key"] for i in client.get("/x/items?unread=true").json()["items"]) == ["alert:warn", "cron:err"]
