"""Advanced Inbox notices: which outcomes post, and what reaches inbox_spool.py."""
from __future__ import annotations

import json
import sys


def test_kind_of_outcomes(ac):
    kind = ac.notices.kind_of
    ok_hybrid = [{"route": "hybrid", "ok": True}]
    assert kind("hybrid", ok_hybrid, False) is None
    assert kind("core", [{"route": "hybrid", "ok": False, "reason": "only 1 sections"}, {"route": "core", "ok": True}],
                False) == "fell-through"
    assert kind("core", [{"route": "core", "ok": True}], False) is None  # validate mode, all fine
    assert kind("rules-fallback", [{"route": "core", "ok": False}, {"route": "rules-fallback", "ok": True}], False) \
        == "rules-fallback"
    assert kind(None, [{"route": "core", "ok": False, "reason": "reply_opener"}], True) == "rejected"
    assert kind(None, [], False) is None


def test_post_goes_inbox_only_with_a_stable_key(ac, tmp_path):
    spool = tmp_path / "plugins" / "advanced-inbox" / "inbox_spool.py"
    spool.parent.mkdir(parents=True)
    out = tmp_path / "args.json"
    spool.write_text(f"import json, sys\njson.dump(sys.argv[1:], open({str(out)!r}, 'w'))\n")
    ac.notices.post(str(tmp_path), "homelab", "rejected", "text", wait=True)
    args = json.loads(out.read_text())
    assert args[:3] == ["notify", "--route", "inbox"]
    assert args[args.index("--key") + 1] == "advanced-compression:homelab:rejected"
    assert args[args.index("--level") + 1] == "warning" and args[-1] == "text"


def test_profile_home_finds_root_inbox_and_missing_inbox_is_silent(ac, tmp_path):
    root = tmp_path
    (root / "plugins" / "advanced-inbox").mkdir(parents=True)
    (root / "plugins" / "advanced-inbox" / "inbox_spool.py").write_text("")
    prof = root / "profiles" / "homelab"
    prof.mkdir(parents=True)
    assert ac.notices.inbox_script(prof) is None


def test_minimal_environment(ac, tmp_path, monkeypatch):
    monkeypatch.setenv('PRIVATE_TOKEN', 'not-for-helper')
    monkeypatch.setattr(ac.notices, 'inbox_script', lambda home: home / 'helper.py')
    seen = []
    monkeypatch.setattr(ac.notices.subprocess, 'run', lambda *a, **kw: seen.append(kw['env']))
    ac.notices.post(str(tmp_path), 'p', 'rejected', 'x', wait=True)
    assert seen == [{'HERMES_HOME': str(tmp_path)}]
    assert ac.notices.post(str(tmp_path / "nowhere"), "p", "rejected", "x") is None


def test_describe_names_each_step(ac):
    text = ac.notices.describe("fell-through", [{"route": "hybrid", "ok": False, "reason": "only 1 sections",
                                                 "seconds": 9.1}, {"route": "core", "ok": True, "seconds": 61.0}], 70.1)
    assert "hybrid: only 1 sections (9.1 s)" in text and "core: ok (61.0 s)" in text and sys.version
