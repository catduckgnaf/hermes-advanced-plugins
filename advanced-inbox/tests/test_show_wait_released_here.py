"""Issue #36: successful Wait released notices need no action and stay hidden (the ``show_wait_released`` setting,
off by default). "Show them here" lists them for one request only, through ``wait_released`` on ``/items`` and
``/bulk`` and ``--wait-released`` on ``hermes advanced-inbox list``, without changing the setting."""
import importlib
import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

inbox = sys.modules["advanced_inbox"]  # loaded by conftest.py
core = inbox.core
hub_mod = importlib.import_module("advanced_inbox.hub")
ROOT = Path(__file__).resolve().parents[1]
WAIT = "kanban:wait:t_9"


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("ADVANCED_INBOX_DIR", str(tmp_path / "inbox"))
    settings = {}
    monkeypatch.setattr(core, "plugin_settings", lambda: settings)
    monkeypatch.setattr(hub_mod, "find_clarify", lambda: None)
    monkeypatch.setattr(hub_mod, "_broadcast", lambda: None)
    with core.Store() as st:
        st.post({"key": WAIT, "section": "kanban", "level": "success", "title": "Wait released: PR", "task": "t_9"})
        st.post({"key": "kanban:wait:t_8", "section": "kanban", "level": "warning", "title": "Wait timed out: X"})
        st.post({"key": "kanban:wait:t_7", "section": "kanban", "level": "warning", "title": "Card needs you: Y"})
    return settings


@pytest.fixture()
def client(env):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    name = "hermes_dashboard_plugin_advanced-inbox"
    spec = importlib.util.spec_from_file_location(name, ROOT / "dashboard" / "plugin_api.py")
    api = importlib.util.module_from_spec(spec)
    sys.modules[name] = api
    spec.loader.exec_module(api)
    app = FastAPI()
    app.include_router(api.router, prefix="/x")
    return TestClient(app)


def keys(out):
    return sorted(i["key"] for i in out["items"])


def test_releases_that_need_attention_show_and_the_clean_one_is_hidden(client):
    out = client.get("/x/items").json()
    assert keys(out) == ["kanban:wait:t_7", "kanban:wait:t_8"]
    assert out["hidden_wait_released"] == 1 and out["sections"]["kanban"]["unread"] == 2


def test_show_them_here_lists_it_for_that_request_only(client, env):
    shown = client.get("/x/items?wait_released=true").json()
    assert WAIT in keys(shown) and shown["hidden_wait_released"] == 0
    assert "show_wait_released" not in env  # no setting changed
    assert WAIT not in keys(client.get("/x/items").json())


def test_bulk_reaches_it_only_while_shown(client):
    assert client.post("/x/bulk", json={"action": "read", "section": "kanban"}).json()["changed"] == 2
    with core.Store() as st:
        assert st.get(WAIT)["read_at"] is None
    assert client.post("/x/bulk", json={"action": "read", "section": "kanban", "wait_released": True}).json()["changed"] == 1
    with core.Store() as st:
        assert st.get(WAIT)["read_at"] is not None


def test_the_setting_still_wins_when_on(client, env):
    env["show_wait_released"] = True
    assert WAIT in keys(client.get("/x/items").json())


def test_cli_list_wait_released(env, capsys):
    inbox._cli(SimpleNamespace(inbox_cmd="list", all=False, json=True, unread=False, level=None, wait_released=False))
    assert WAIT not in [i["key"] for i in json.loads(capsys.readouterr().out)["items"]]
    inbox._cli(SimpleNamespace(inbox_cmd="list", all=False, json=True, unread=False, level=None, wait_released=True))
    assert WAIT in [i["key"] for i in json.loads(capsys.readouterr().out)["items"]]
