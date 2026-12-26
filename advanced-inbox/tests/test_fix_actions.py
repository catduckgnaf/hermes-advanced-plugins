"""Fix actions on notices (issue #38): a posting plugin attaches ``{id, label, args}`` actions, the page shows them
as buttons, and ``act(..., "fix")`` runs one through the source plugin's ``inbox_fix`` seam with the stored
arguments. Success resolves the notice, failure keeps it an error with the message, and nothing is ever a command."""
import importlib
import importlib.util
import json
import sqlite3
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

inbox = sys.modules["advanced_inbox"]  # loaded by conftest.py
core = inbox.core
hub_mod = importlib.import_module("advanced_inbox.hub")
spool = importlib.import_module("advanced_inbox.inbox_spool")
ROOT = Path(__file__).resolve().parents[1]
KEY = "skill-review:failed:default:c65646cb"
ARGS = {"id": "c65646cb", "profile": "default"}
ACTIONS = [{"id": "retry", "label": "Retry", "args": ARGS}, {"id": "reject", "label": "Reject proposal", "args": ARGS}]


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("ADVANCED_INBOX_DIR", str(tmp_path / "inbox"))
    monkeypatch.setattr(core, "plugin_settings", lambda: {})
    monkeypatch.setattr(hub_mod, "find_clarify", lambda: None)
    monkeypatch.setattr(hub_mod, "_broadcast", lambda: None)
    return tmp_path


def failed(**kw):
    with core.Store() as st:
        st.post({"key": KEY, "section": "skill-review", "level": "error", "title": "Approve failed: law-school-essay",
                 "text": "Skill not found in active profile.", "actions": ACTIONS, **kw})


def row(key=KEY):
    with core.Store() as st:
        return st.get(key)


class Seam:
    """A source plugin's seam that records calls and answers what the test says."""
    INBOX_FIX = 1

    def __init__(self, answer=None, raises=None, post=None):
        self.calls, self.answer, self.raises, self.post = [], answer or {"ok": True, "done": True}, raises, post

    def inbox_fix(self, key, action_id, args):
        self.calls.append((key, action_id, args))
        if self.post:
            self.post()
        if self.raises:
            raise self.raises
        return self.answer


def hub(seam=None, wanted=None):
    def fixer(name):
        if wanted is not None:
            wanted.append(name)
        return seam
    return hub_mod.Hub(clarify=lambda: None, broadcast=lambda: None, fixer=fixer)


# ------------------------------------------------------------------ validation and storage

def test_actions_are_validated_and_stored_as_data(env):
    stored = core.clean_actions(json.dumps(ACTIONS), "skill-review")
    assert json.loads(stored) == ACTIONS
    assert core.clean_actions(None, "alerts") is None and core.clean_actions([], "skill-review") is None
    bad = [
        ([{"id": "Retry!", "label": "x"}], "skill-review"),                       # id shape
        ([{"id": "retry", "label": " "}], "skill-review"),                         # label
        ([{"id": "retry", "label": "a"}, {"id": "retry", "label": "b"}], "skill-review"),  # duplicate id
        ([{"id": f"a{i}", "label": "x"} for i in range(5)], "skill-review"),       # too many
        ([{"id": "retry", "label": "x", "args": {"cmd": ["rm", "-rf"]}}], "skill-review"),  # nested args
        ([{"id": "retry", "label": "x", "args": {"bad key": 1}}], "skill-review"),
        ([{"id": "retry", "label": "x", "args": {"s": "y" * 201}}], "skill-review"),
        ([{"id": "retry", "label": "x"}], "alerts"),                               # no plugin behind alerts
        ([{"id": "retry", "label": "x"}], "custom"),
        ("not json", "cron"),
        ({"id": "retry"}, "cron"),
    ]
    for raw, section in bad:
        with pytest.raises(ValueError):
            core.clean_actions(raw, section)


def test_the_page_gets_id_and_label_but_never_the_args(env):
    failed()
    item = hub().items()["items"][0]
    assert item["actions"] == [{"id": "retry", "label": "Retry"}, {"id": "reject", "label": "Reject proposal"}]
    assert "c65646cb" not in json.dumps(item["actions"]) and item["note"] == ""


def test_the_spool_cli_posts_actions(env, capsys):
    assert spool.main(["notify", "--route", "inbox", "--section", "skill-review", "--level", "error", "--key", KEY,
                       "--title", "Approve failed", "--actions", json.dumps(ACTIONS), "boom"]) == 0
    assert json.loads(row()["actions"]) == ACTIONS
    assert spool.main(["notify", "--route", "inbox", "--section", "alerts", "--actions", json.dumps(ACTIONS),
                       "x"]) == 2
    assert "fix actions" in capsys.readouterr().err


def test_an_older_store_gains_the_columns(env):
    env_dir = env / "inbox"
    env_dir.mkdir(parents=True)
    db = sqlite3.connect(env_dir / "inbox.db")
    db.executescript("""CREATE TABLE notice(key TEXT PRIMARY KEY, section TEXT NOT NULL, level TEXT NOT NULL,
      title TEXT, text TEXT, profile TEXT, source TEXT, task TEXT, board TEXT, count INTEGER NOT NULL DEFAULT 1,
      first_seen REAL, last_seen REAL, read_at REAL, cleared_at REAL);
      CREATE TABLE meta(k TEXT PRIMARY KEY, v TEXT);
      INSERT INTO notice(key, section, level, title, first_seen, last_seen) VALUES('old', 'cron', 'info', 'Old', 1, 1);""")
    db.commit()
    db.close()
    failed()
    assert row("old")["actions"] is None and row("old")["fix_claim"] is None and json.loads(row()["actions"]) == ACTIONS


def test_a_repost_replaces_actions_and_drops_the_note(env):
    failed()
    with core.Store() as st:
        st.fixed(KEY, "Retry failed: nope", "error", keep_actions=True)
        st.post({"key": KEY, "section": "skill-review", "level": "success", "title": "Approved on retry"})
    r = row()
    assert (r["level"], r["actions"], r["note"], r["read_at"]) == ("success", None, None, None)


# ------------------------------------------------------------------ running a fix

def test_a_fix_runs_in_the_source_plugin_with_the_stored_args(env):
    failed()
    seam, wanted = Seam({"ok": True, "done": True, "message": "c65646cb: rejected."}), []
    out = hub(seam, wanted).act(KEY, "fix", fix="reject")
    assert wanted == ["advanced-skill-review"] and seam.calls == [(KEY, "reject", ARGS)]
    assert out["ok"] and out["item"]["level"] == "success" and out["item"]["actions"] == []
    assert out["item"]["read"] and out["item"]["note"] == "Reject proposal: c65646cb: rejected."


def test_a_fix_still_working_is_marked_info_without_buttons(env):
    failed()
    out = hub(Seam({"ok": True, "done": False, "message": "approved. Applying in the background."})).act(
        KEY, "fix", fix="retry")
    assert out["ok"] and out["item"]["level"] == "info" and out["item"]["actions"] == []


def test_a_failed_fix_stays_an_error_with_its_message_and_buttons(env):
    failed()
    out = hub(Seam({"ok": False, "message": "Skill still missing"})).act(KEY, "fix", fix="retry")
    assert not out["ok"] and out["item"]["level"] == "error"
    assert out["item"]["note"] == "Retry failed: Skill still missing" and len(out["item"]["actions"]) == 2


def test_a_seam_that_raises_is_a_failed_fix(env):
    failed()
    out = hub(Seam(raises=RuntimeError("disk full"))).act(KEY, "fix", fix="retry")
    assert not out["ok"] and "disk full" in out["message"] and row()["level"] == "error"


def test_an_outcome_the_plugin_posted_meanwhile_stands(env):
    failed()

    def post_success():
        with core.Store() as st:
            st.post({"key": KEY, "section": "skill-review", "level": "success", "title": "Approved on retry"})
    out = hub(Seam({"ok": True, "done": False, "message": "applying"}, post=post_success)).act(KEY, "fix", fix="retry")
    assert out["ok"] and row()["level"] == "success" and row()["note"] is None


def test_an_outcome_is_recorded_only_on_the_post_that_was_fixed(env):
    failed()
    old = row()
    failed()
    with core.Store() as st:
        assert not st.fixed(KEY, "Retry: done", "success", keep_actions=False, seen=(old["count"], old["last_seen"]))
        assert row()["note"] is None and row()["level"] == "error" and not st.claim_fix(old) and row()["read_at"] is None
        assert st.claim_fix(row())


@pytest.mark.parametrize("second", ["retry", "reject"])
def test_two_requests_at_once_run_one_fix(env, second):
    failed()
    seam, late = Seam({"ok": False, "message": "Skill still missing"}), []

    def another_request():  # arrives while the first fix is still inside the plugin
        if not late:
            late.append(None)
            late[0] = hub(seam).act(KEY, "fix", fix=second)
    seam.post = another_request
    out = hub(seam).act(KEY, "fix", fix="retry")
    assert seam.calls == [(KEY, "retry", ARGS)]
    assert not late[0]["ok"] and "already running" in late[0]["message"]
    assert out["item"]["note"] == "Retry failed: Skill still missing"
    # The failed fix ended its claim, so the owner can try again.
    hub(seam).act(KEY, "fix", fix="retry")
    assert len(seam.calls) == 2


def test_a_request_from_before_a_failed_fix_does_not_run_it_again(env):
    failed()
    seam = Seam({"ok": False, "message": "Skill still missing"})
    first = []

    def slow_lookup(name):  # this request read the notice; another one runs the whole fix before it can claim
        if not first:
            first.append(None)
            first[0] = hub(seam).act(KEY, "fix", fix="retry")
        return seam
    late = hub_mod.Hub(clarify=lambda: None, broadcast=lambda: None, fixer=slow_lookup).act(KEY, "fix", fix="retry")
    assert late["changed"] and len(seam.calls) == 1 and first[0]["message"] == "Skill still missing"


@pytest.mark.parametrize("second", ["retry", "reject"])
@pytest.mark.parametrize("answer", [{"ok": False, "message": "Skill still missing"}, {"ok": True, "done": True}])
def test_a_repost_while_a_fix_runs_does_not_let_a_second_one_start(env, second, answer):
    failed()
    seam, late = Seam(answer), []

    def repost_then_another_request():  # the plugin posts the notice again, buttons included, before it returns
        if not late:
            late.append(None)
            failed()
            late[0] = hub(seam).act(KEY, "fix", fix=second)
    seam.post = repost_then_another_request
    hub(seam).act(KEY, "fix", fix="retry")
    assert seam.calls == [(KEY, "retry", ARGS)]
    assert not late[0]["ok"] and "already running" in late[0]["message"]
    # The newer post stands as posted, and it can be fixed once the first fix has returned.
    now = row()
    assert (now["count"], now["level"], now["note"], json.loads(now["actions"])) == (2, "error", None, ACTIONS)
    hub(seam).act(KEY, "fix", fix="retry")
    assert len(seam.calls) == 2


def test_ending_a_claim_leaves_a_newer_claim_alone(env):
    failed()
    now = [1000.0]
    with core.Store(clock=lambda: now[0]) as st:
        dead = st.claim_fix(st.get(KEY))
        now[0] += 1
        claim = st.claim_fix(st.get(KEY))
        st.end_fix(KEY, dead)
        assert row()["fix_claim"] == claim
        st.end_fix(KEY, claim)
        assert row()["fix_claim"] == -claim


def test_a_slow_fix_keeps_its_notice_however_long_it_runs(env, monkeypatch):
    failed()
    seam, late, real = Seam({"ok": False, "message": "Skill still missing"}), [], core.time.time

    def days_later():
        if not late:
            late.append(None)
            monkeypatch.setattr(core.Store.__init__, "__defaults__", (None, lambda: real() + 5 * core.DAY))
            late[0] = hub(seam).act(KEY, "fix", fix="retry")
    seam.post = days_later
    hub(seam).act(KEY, "fix", fix="retry")
    assert len(seam.calls) == 1 and "already running" in late[0]["message"]


def test_the_lock_is_per_notice(env):
    with core.Store() as st, st.fix_lock("a") as a, st.fix_lock("a") as again, st.fix_lock("b") as b:
        assert (a, again, b) == (True, False, True)
    with core.Store() as st, st.fix_lock("a") as a:
        assert a


def test_another_process_keeps_the_fix_until_it_dies(env):
    failed()
    code = ("import importlib.util, sys, time\n"
            "spec = importlib.util.spec_from_file_location('inbox_core', sys.argv[1])\n"
            "core = importlib.util.module_from_spec(spec); sys.modules['inbox_core'] = core\n"
            "spec.loader.exec_module(core)\n"
            "st = core.Store()\n"
            "with st.fix_lock(sys.argv[2]) as free:\n"
            "    print(free, bool(st.claim_fix(st.get(sys.argv[2]))), flush=True)\n"
            "    time.sleep(120)\n")
    other = subprocess.Popen([sys.executable, "-c", code, str(ROOT / "core.py"), KEY], stdout=subprocess.PIPE, text=True)
    seam = Seam()
    try:
        assert other.stdout.readline().split() == ["True", "True"]
        out = hub(seam).act(KEY, "fix", fix="retry")
        assert not out["ok"] and "already running" in out["message"] and seam.calls == []
    finally:
        other.kill()
        other.wait()
        other.stdout.close()
    assert row()["fix_claim"] > 0  # the dead process never ended its claim
    assert hub(seam).act(KEY, "fix", fix="retry")["ok"] and len(seam.calls) == 1


def test_only_offered_fixes_run(env):
    failed()
    seam = Seam()
    assert not hub(seam).act(KEY, "fix", fix="delete-everything")["ok"]
    with core.Store() as st:
        st.clear([KEY])
    assert not hub(seam).act(KEY, "fix", fix="retry")["ok"]
    assert seam.calls == []


def test_without_the_plugin_the_fix_says_so(env):
    failed()
    out = hub(None).act(KEY, "fix", fix="retry")
    assert not out["ok"] and "advanced-skill-review is not enabled" in out["message"]
    assert row()["level"] == "error" and row()["note"] is None


def test_fix_over_the_backend_route(env, monkeypatch):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    name = "hermes_dashboard_plugin_advanced-inbox"
    spec = importlib.util.spec_from_file_location(name, ROOT / "dashboard" / "plugin_api.py")
    api = importlib.util.module_from_spec(spec)
    sys.modules[name] = api
    spec.loader.exec_module(api)
    seam = Seam({"ok": True, "done": True, "message": "rejected"})
    monkeypatch.setattr(hub_mod, "find_fixer", lambda name: seam)
    app = FastAPI()
    app.include_router(api.router, prefix="/x")
    client = TestClient(app)
    failed()
    got = client.post("/x/act", json={"key": KEY, "action": "fix", "fix": "reject"}).json()
    assert got["ok"] and seam.calls == [(KEY, "reject", ARGS)]
    # The client names an action, never its arguments.
    assert client.post("/x/act", json={"key": KEY, "action": "fix", "fix": "x" * 40}).status_code == 422


def test_cli_fix(env, monkeypatch, capsys):
    failed()
    monkeypatch.setattr(hub_mod, "find_fixer", lambda name: Seam({"ok": True, "done": True, "message": "rejected"}))
    with pytest.raises(SystemExit) as exit_:
        inbox._cli(SimpleNamespace(inbox_cmd="fix", key=KEY, action_id="reject"))
    assert exit_.value.code == 0 and "rejected" in capsys.readouterr().out


# ------------------------------------------------------------------ finding the seam

def _fake_plugin(home, name, body):
    pdir = home / "plugins" / name
    pdir.mkdir(parents=True)
    (pdir / "__init__.py").write_text(body, encoding="utf-8")
    return pdir


SEAM_SRC = """
INBOX_FIX = 1
_ctx = None
def inbox_ready():
    return _ctx is not None
def inbox_bind(ctx):
    global _ctx
    _ctx = ctx
def inbox_fix(key, action_id, args):
    return {"ok": True, "done": True, "message": str(_ctx.get_config("greeting", "none"))}
"""


def test_find_fixer_needs_the_plugin_enabled_in_this_profile(env, monkeypatch):
    _fake_plugin(env, "advanced-cron", SEAM_SRC)
    monkeypatch.setattr(core, "profile_home", lambda: env)
    monkeypatch.setattr(hub_mod, "enabled_plugins", lambda: [])
    assert hub_mod.find_fixer("advanced-cron") is None
    monkeypatch.setattr(hub_mod, "enabled_plugins", lambda: ["advanced-cron", "some-other-plugin"])
    assert hub_mod.find_fixer("some-other-plugin") is None  # only the plugins behind a section


@pytest.mark.parametrize('name', ['advanced-cron', 'advanced-clarify'])
def test_fallback_follows_install(tmp_path, monkeypatch, name):
    env = tmp_path
    monkeypatch.setattr(hub_mod, 'enabled_plugins', lambda: [name])
    monkeypatch.setattr(hub_mod, '_clarify_enabled', lambda: True)
    for home in (env, env / 'profiles' / 'other'):
        _fake_plugin(home, name, SEAM_SRC + '\nINBOX_SEAM = 1\n_S = {}\nfrom .marker import value\n')
        (home / 'plugins' / name / 'marker.py').write_text(f'value = {home.name!r}')
        monkeypatch.setattr(core, 'profile_home', lambda: home)
        mod = hub_mod.find_clarify() if name == 'advanced-clarify' else hub_mod.find_fixer(name)
        assert mod.value == home.name


def test_find_fixer_loads_a_bound_copy(env, monkeypatch):
    _fake_plugin(env, "advanced-cron", SEAM_SRC)
    (env / "config.yaml").write_text("plugins:\n  enabled: [advanced-cron]\n  entries:\n    advanced-cron:\n"
                                     "      settings:\n        greeting: hello\n", encoding="utf-8")
    monkeypatch.setenv("HERMES_HOME", str(env))
    monkeypatch.setattr(core, "profile_home", lambda: env)
    sys.modules.pop("advanced_inbox_fix_advanced_cron", None)
    try:
        mod = hub_mod.find_fixer("advanced-cron")
        assert mod is not None and mod.inbox_ready()
        assert mod.inbox_fix("k", "a", {})["message"] == "hello"
    finally:
        sys.modules.pop("advanced_inbox_fix_advanced_cron", None)


def test_find_fixer_ignores_a_plugin_without_a_seam(env, monkeypatch):
    _fake_plugin(env, "advanced-kanban", "X = 1\n")
    monkeypatch.setattr(core, "profile_home", lambda: env)
    monkeypatch.setattr(hub_mod, "enabled_plugins", lambda: ["advanced-kanban"])
    sys.modules.pop("advanced_inbox_fix_advanced_kanban", None)
    try:
        assert hub_mod.find_fixer("advanced-kanban") is None
    finally:
        sys.modules.pop("advanced_inbox_fix_advanced_kanban", None)
