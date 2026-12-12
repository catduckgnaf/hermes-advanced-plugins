"""Humanizer placement: one fixed, declarative plan staged as an exact diff bound to the canonical package
hash, decided only by the owner through /skill-review (and listed in the daily digest). Everything here
runs in a throwaway root with 16 synthetic profiles; nothing touches a live home, guard or setting."""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

FIXTURES = Path(__file__).resolve().parent / "fixtures"
INCLUDED = ["default", "personal", "work", "ang", "pixelandpatina", "fastmail", "lawfirm", "lawmatters", "lawschool"]
EXCLUDED = ["homelab", "coding", "cloudflare", "networking", "piratearr", "homeassistant", "3dprinting"]
REL = "creative/humanizer"
SKILL_MD = "---\nname: humanizer\ndescription: Humanize prose\n---\n\n# Humanizer\n\nFor legal work, humanize only the surrounding prose.\n"
REFERENCE = "# Patterns\n\nCut the filler.\n"

GUARD = '''"""Skill placement policy (synthetic copy of the live guard's shape)."""
NONE = frozenset()
R, CODING, P3D, HL = "root", "coding", "3dprinting", "homelab"
LAW = {"lawfirm", "lawmatters", "lawschool"}

POLICY = {
    "supercharge": NONE, "xurl": NONE,
    "web-perf": {CODING},
    "humanizer": {R, "ang", "pcrealty", "personal", "pixelandpatina", "work"},
    "llm-wiki": {R, HL, "lawfirm", "personal"}, "blogwatcher": {R},
    "legal-docx-gate": set(LAW), "legal-pdf-gate": set(LAW),
    "pc-realty": {"pcrealty", "work"},
}
'''

LAWFIRM_CONFIG = """model:
  default: B50
skills:
  external_dirs:
  - /synthetic/drive-filing
  disabled:
  - architecture-diagram
  - gif-search
  - humanizer
  - llama-cpp
  - xurl
  write_approval: true
  creation_nudge_interval: 0
legal:
  require_citation_check: true
  keep_exact_quotations: true
"""
OTHER_DISABLES_HUMANIZER = "skills:\n  disabled:\n  - gif-search\n  - humanizer\n  write_approval: true\n"
PLAIN = "model:\n  default: B50\nskills:\n  write_approval: true\n  disabled:\n  - xurl\n"


def sha_tree(path: Path) -> str:
    h = hashlib.sha256()
    for f in sorted(p for p in path.rglob("*") if p.is_file()):
        h.update(str(f.relative_to(path)).encode() + b"\0" + f.read_bytes())
    return h.hexdigest()


def snapshot(base: Path, skip: tuple[str, ...] = ("plugin-data",)) -> dict[str, str]:
    out = {}
    for f in sorted(p for p in base.rglob("*") if p.is_file()):
        rel = f.relative_to(base)
        if rel.parts[0] in skip or "__pycache__" in rel.parts:
            continue
        out[str(rel)] = hashlib.sha256(f.read_bytes()).hexdigest()
    return out


def home_of(root: Path, name: str) -> Path:
    return root if name == "default" else root / "profiles" / name


@pytest.fixture
def fleet(hermes, plugin, monkeypatch, tmp_path):
    root, _coding = hermes
    # Sixteen profiles: the fixture already made the root and coding.
    for name in INCLUDED + EXCLUDED:
        home = home_of(root, name)
        home.mkdir(parents=True, exist_ok=True)
        cfg = {"lawfirm": LAWFIRM_CONFIG, "3dprinting": OTHER_DISABLES_HUMANIZER, "cloudflare": OTHER_DISABLES_HUMANIZER,
               "homeassistant": OTHER_DISABLES_HUMANIZER}.get(name, PLAIN)
        if name != "coding" and name != "default":
            (home / "config.yaml").write_text(cfg)
        (home / "skills").mkdir(exist_ok=True)
    # The canonical package in the skills checkout, and the sync tool and its state.
    repo = root / "skills-repo" / "skills" / "creative" / "humanizer"
    (repo / "references").mkdir(parents=True)
    (repo / "SKILL.md").write_text(SKILL_MD)
    (repo / "references" / "patterns.md").write_text(REFERENCE)
    (root / "scripts").mkdir()
    shutil.copy(FIXTURES / "skills_sync.py", root / "scripts" / "skills_sync.py")
    # Today: five unmanaged identical copies (root and four profiles); hidden archives are not live skills.
    for name in ("default", "personal", "work", "ang", "pixelandpatina"):
        shutil.copytree(repo, home_of(root, name) / "skills" / "creative" / "humanizer")
    for name in ("lawmatters", "lawschool"):
        shutil.copytree(repo, home_of(root, name) / "skills" / ".archive" / "humanizer")
    guard = tmp_path / ".config" / "hermes-headless-guard" / "skills_policy.py"
    guard.parent.mkdir(parents=True)
    guard.write_text(GUARD)
    (root / "state").mkdir(exist_ok=True)
    (root / "state" / "skills-sync.json").write_text(json.dumps({"copies": {}}))
    plugin.ctx.profile_name = "default"
    plugin.ctx.settings.update(all_profiles=True, kanban_card=False)
    return SimpleNamespace(root=root, repo=repo, guard=guard, plugin=plugin, tmp=tmp_path,
                           lawfirm=root / "profiles" / "lawfirm" / "config.yaml")


def pl(fleet):
    return fleet.plugin.placement


def propose(fleet):
    out = pl(fleet).propose(fleet.root)
    assert out["ok"], out
    return out["id"]


def change_canonical_package(fleet):
    """Model an authorized canonical edit with unchanged local copies synchronized to it."""
    changed = SKILL_MD + "\nMore.\n"
    (fleet.repo / "SKILL.md").write_text(changed)
    for name in ("default", "personal", "work", "ang", "pixelandpatina"):
        (home_of(fleet.root, name) / "skills" / REL / "SKILL.md").write_text(changed)


def approve(fleet, pid):
    return pl(fleet).decide(fleet.root, pid, "approve")


def sync_state(fleet) -> dict:
    return json.loads((fleet.root / "state" / "skills-sync.json").read_text())["copies"]


def resolved(fleet) -> dict:
    return {n: pl(fleet).resolve(fleet.root, n) for n in INCLUDED + EXCLUDED}


# --------------------------------------------------------------------------- the plan itself

def test_plan_is_exactly_the_sixteen_profiles(fleet):
    p = pl(fleet)
    assert list(p.INCLUDE) == INCLUDED and list(p.EXCLUDE) == EXCLUDED
    assert len(set(p.INCLUDE) | set(p.EXCLUDE)) == 16
    assert p.REL == REL and p.ENABLE_PROFILES == ("lawfirm",)


def test_live_state_is_reported_apart_from_the_proposal(fleet):
    before = resolved(fleet)
    for n in ("default", "personal", "work", "ang", "pixelandpatina"):
        assert before[n]["present"] and not before[n]["managed"] and before[n]["guard_allows"] is (n != "default" or True)
    for n in ("fastmail", "lawfirm", "lawmatters", "lawschool"):
        assert not before[n]["present"] and not before[n]["guard_allows"] and not before[n]["loadable"]
    assert before["lawfirm"]["disabled"] is True
    assert not any(before[n]["loadable"] for n in EXCLUDED)
    assert not any(before[n]["loadable"] for n in INCLUDED)  # nothing is managed yet: none is "resolved" today


def test_proposal_is_an_exact_diff_bound_to_the_package_hash(fleet):
    out = pl(fleet).propose(fleet.root)
    assert out["ok"]
    pkg = pl(fleet).package_hash(pl(fleet).source_dir(fleet.root))
    plan = pl(fleet).build(fleet.root)
    assert plan["package"] == pkg and pkg in plan["diff"]
    assert "-  - humanizer" in plan["diff"] and '+    "humanizer": {R, "ang", "pcrealty", "personal", "pixelandpatina", "work", "fastmail", "lawfirm", "lawmatters", "lawschool"},' in plan["diff"]
    assert plan["digest"] == pl(fleet).build(fleet.root)["digest"]  # stable
    assert out["id"] == plan["digest"][:12]
    change_canonical_package(fleet)  # same plan shape, synchronized copies, different package content
    other = pl(fleet).build(fleet.root)
    assert other["package"] != pkg and other["digest"] != plan["digest"]


def test_proposing_writes_nothing_but_plugin_data(fleet):
    before = snapshot(fleet.root) | snapshot(fleet.tmp / ".config")
    propose(fleet)
    assert snapshot(fleet.root) | snapshot(fleet.tmp / ".config") == before


# --------------------------------------------------------------------------- approved placement

def test_approval_places_all_sixteen_profiles_as_planned(fleet):
    pid = propose(fleet)
    ok, out = approve(fleet, pid)
    assert ok, out
    got = {n: (r["loadable"], r["present"], r["managed"], r["disabled"], r["guard_allows"]) for n, r in resolved(fleet).items()}
    assert got == {**{n: (True, True, True, False, True) for n in INCLUDED},
                   **{n: (False, False, False, n in ("cloudflare", "homeassistant", "3dprinting"), False) for n in EXCLUDED}}
    copies = sync_state(fleet)
    keys = sorted(k for k in copies if k.endswith(REL))
    assert keys == sorted(f"{'root' if n == 'default' else n}|{REL}" for n in INCLUDED)
    pkg = pl(fleet).package_hash(fleet.repo)
    assert {copies[k]["hash"] for k in keys} == {pkg}
    for n in INCLUDED:
        assert sha_tree(home_of(fleet.root, n) / "skills" / "creative" / "humanizer") == sha_tree(fleet.repo)
    assert pl(fleet).build(fleet.root)["ops"] == []  # nothing left to do
    run = subprocess.run([sys.executable, str(fleet.root / "scripts" / "skills_sync.py"), "check"], capture_output=True, text=True)
    assert run.returncode == 0, run.stdout + run.stderr


def test_managed_adoption_keeps_identical_copies_byte_for_byte(fleet):
    before = {n: sha_tree(home_of(fleet.root, n) / "skills" / "creative" / "humanizer") for n in ("default", "personal", "work", "ang", "pixelandpatina")}
    plan = pl(fleet).build(fleet.root)
    modes = {o["profile"]: o["mode"] for o in plan["ops"] if o["op"] == "place"}
    assert modes == {**{n: "adopt" for n in before}, **{n: "add" for n in ("fastmail", "lawfirm", "lawmatters", "lawschool")}}
    ok, out = approve(fleet, propose(fleet))
    assert ok, out
    assert {n: sha_tree(home_of(fleet.root, n) / "skills" / "creative" / "humanizer") for n in before} == before
    assert (home_of(fleet.root, "lawmatters") / "skills" / ".archive" / "humanizer").is_dir()  # hidden archive untouched


def test_an_edited_local_copy_is_never_adopted_or_overwritten(fleet):
    mine = home_of(fleet.root, "work") / "skills" / "creative" / "humanizer" / "SKILL.md"
    mine.write_text(SKILL_MD + "\nLocal edit.\n")
    out = pl(fleet).propose(fleet.root)
    assert not out["ok"] and "work" in out["message"] and "differs" in out["message"]
    assert mine.read_text().endswith("Local edit.\n")


def test_guard_allowlist_gains_exactly_the_four_profiles(fleet):
    before = fleet.guard.read_text()
    ok, out = approve(fleet, propose(fleet))
    assert ok, out
    after = fleet.guard.read_text()
    old, new = before.splitlines(), after.splitlines()
    changed = [(a, b) for a, b in zip(old, new) if a != b]
    assert len(old) == len(new) and len(changed) == 1
    assert changed[0][1] == '    "humanizer": {R, "ang", "pcrealty", "personal", "pixelandpatina", "work", "fastmail", "lawfirm", "lawmatters", "lawschool"},'
    ns: dict = {}
    exec(compile(after, "guard", "exec"), ns)
    allowed = ns["POLICY"]["humanizer"]
    assert allowed == {"root", "ang", "pcrealty", "personal", "pixelandpatina", "work", "fastmail", "lawfirm", "lawmatters", "lawschool"}
    assert not allowed & set(EXCLUDED)
    assert ns["POLICY"]["legal-docx-gate"] == {"lawfirm", "lawmatters", "lawschool"} == ns["POLICY"]["legal-pdf-gate"]
    assert ns["POLICY"]["pc-realty"] == {"pcrealty", "work"}  # unrelated entries and the guard's other profiles stay


def test_only_the_law_firm_humanizer_disable_is_removed(fleet):
    from hermes_yaml import safe_load
    before_text = fleet.lawfirm.read_text()
    others = {n: (home_of(fleet.root, n) / "config.yaml").read_bytes() for n in INCLUDED + EXCLUDED
              if n not in ("lawfirm", "default") and (home_of(fleet.root, n) / "config.yaml").exists()}
    ok, out = approve(fleet, propose(fleet))
    assert ok, out
    after_text = fleet.lawfirm.read_text()
    assert before_text.replace("  - humanizer\n", "") == after_text  # one line, nothing else moved
    b, a = safe_load(before_text), safe_load(after_text)
    assert b["skills"]["disabled"] == ["architecture-diagram", "gif-search", "humanizer", "llama-cpp", "xurl"]
    assert a["skills"]["disabled"] == ["architecture-diagram", "gif-search", "llama-cpp", "xurl"]
    b["skills"]["disabled"] = a["skills"]["disabled"]
    assert a == b and a["legal"] == {"require_citation_check": True, "keep_exact_quotations": True}
    assert {n: (home_of(fleet.root, n) / "config.yaml").read_bytes() for n in others} == others  # incl. 3dprinting's own disable


def test_unrelated_state_survives_an_approved_placement(fleet):
    other = fleet.root / "skills" / "devops" / "demo"
    other.mkdir(parents=True)
    (other / "SKILL.md").write_text("---\nname: demo\ndescription: d\n---\n")
    st = fleet.root / "state" / "skills-sync.json"
    st.write_text(json.dumps({"copies": {"root|devops/demo": {"source": "/x/demo", "hash": "abc", "synced_at": "t"}}, "note": "keep"}))
    ok, out = approve(fleet, propose(fleet))
    assert ok, out
    data = json.loads(st.read_text())
    assert data["note"] == "keep" and data["copies"]["root|devops/demo"] == {"source": "/x/demo", "hash": "abc", "synced_at": "t"}
    assert (other / "SKILL.md").read_text().startswith("---\nname: demo")


# --------------------------------------------------------------------------- denial, replay, drift, missing source

def test_denial_is_final_and_changes_nothing(fleet):
    snap = snapshot(fleet.root) | snapshot(fleet.tmp / ".config")
    pid = propose(fleet)
    ok, out = pl(fleet).decide(fleet.root, pid, "reject")
    assert ok
    assert snapshot(fleet.root) | snapshot(fleet.tmp / ".config") == snap
    ok, out = approve(fleet, pid)
    assert not ok and "rejected" in out
    again = pl(fleet).propose(fleet.root)
    assert not again["ok"] and "rejected" in again["message"]
    change_canonical_package(fleet)  # a changed package is a new question; all extant copies still match it
    assert pl(fleet).propose(fleet.root)["ok"]


def test_an_approval_is_single_use(fleet):
    pid = propose(fleet)
    assert approve(fleet, pid)[0]
    ok, out = approve(fleet, pid)
    assert not ok and "applied" in out
    fleet.lawfirm.write_text(LAWFIRM_CONFIG)  # someone puts the disable back
    snap = snapshot(fleet.root)
    ok, out = approve(fleet, pid)
    assert not ok and snapshot(fleet.root) == snap  # the old approval does not re-apply it
    assert pl(fleet).propose(fleet.root)["ok"]  # a new question needs a new approval


@pytest.mark.parametrize("drift", ["lawfirm-config", "guard", "source", "local-copy", "managed-elsewhere"])
def test_drift_since_the_proposal_refuses_everything(fleet, drift):
    pid = propose(fleet)
    if drift == "lawfirm-config":
        fleet.lawfirm.write_text(LAWFIRM_CONFIG + "extra:\n  unrelated: 1\n")
    elif drift == "guard":
        fleet.guard.write_text(GUARD + "\n# touched\n")
    elif drift == "source":
        (fleet.repo / "SKILL.md").write_text(SKILL_MD + "\nChanged after approval was asked.\n")
    elif drift == "local-copy":
        (home_of(fleet.root, "ang") / "skills" / "creative" / "humanizer" / "SKILL.md").write_text("edited")
    else:
        st = fleet.root / "state" / "skills-sync.json"
        st.write_text(json.dumps({"copies": {f"personal|{REL}": {"source": "/elsewhere/humanizer", "hash": "x", "synced_at": "t"}}}))
    snap = snapshot(fleet.root) | snapshot(fleet.tmp / ".config")
    ok, out = approve(fleet, pid)
    assert not ok and ("changed" in out or "drift" in out or "differs" in out or "another source" in out), out
    assert snapshot(fleet.root) | snapshot(fleet.tmp / ".config") == snap
    rec = json.loads((fleet.root / "plugin-data" / "advanced-skill-review" / "state.json").read_text())["placements"][pid]
    assert rec["status"] == "drifted"
    assert not pl(fleet).decide(fleet.root, pid, "approve")[0]  # a drifted approval stays dead


def test_missing_source_fails_closed(fleet):
    shutil.rmtree(fleet.repo)
    out = pl(fleet).propose(fleet.root)
    assert not out["ok"] and "canonical" in out["message"] and "missing" in out["message"]
    state = fleet.root / "plugin-data" / "advanced-skill-review" / "state.json"
    assert not state.exists() or not json.loads(state.read_text()).get("placements")


def test_source_removed_after_the_proposal_refuses(fleet):
    pid = propose(fleet)
    shutil.rmtree(fleet.repo)
    snap = snapshot(fleet.root) | snapshot(fleet.tmp / ".config")
    ok, out = approve(fleet, pid)
    assert not ok and "canonical" in out
    assert snapshot(fleet.root) | snapshot(fleet.tmp / ".config") == snap


def test_a_package_that_is_not_a_plain_folder_is_refused(fleet):
    (fleet.repo / "link.md").symlink_to("/etc/hostname")
    out = pl(fleet).propose(fleet.root)
    assert not out["ok"] and "link" in out["message"]


# --------------------------------------------------------------------------- scope: stray copies and other disables

@pytest.mark.parametrize("where", ["copy", "managed", "guard"])
def test_an_excluded_profile_holding_it_blocks_the_plan(fleet, where):
    if where == "copy":
        shutil.copytree(fleet.repo, home_of(fleet.root, "homelab") / "skills" / "creative" / "humanizer")
    elif where == "managed":
        (fleet.root / "state" / "skills-sync.json").write_text(json.dumps({"copies": {f"networking|{REL}": {"source": "x", "hash": "y"}}}))
    else:
        fleet.guard.write_text(GUARD.replace('"work"}', '"work", "coding"}', 1))
    out = pl(fleet).propose(fleet.root)
    assert not out["ok"] and ("homelab" in out["message"] or "networking" in out["message"] or "coding" in out["message"])


def test_another_included_profile_disabling_it_is_not_removed(fleet):
    (fleet.root / "profiles" / "fastmail" / "config.yaml").write_text(OTHER_DISABLES_HUMANIZER)
    out = pl(fleet).propose(fleet.root)
    assert not out["ok"] and "fastmail" in out["message"] and "disable" in out["message"]


def test_a_copy_in_another_category_is_not_duplicated(fleet):
    shutil.copytree(fleet.repo, home_of(fleet.root, "fastmail") / "skills" / "writing" / "humanizer")
    out = pl(fleet).propose(fleet.root)
    assert not out["ok"] and "fastmail" in out["message"] and "writing/humanizer" in out["message"]


@pytest.mark.parametrize("text", ["skills:\n  disabled: [gif-search, humanizer]\n", "skills:\n  disabled:\n  - gif-search\n",
                                  "skills:\n  disabled:\n  - humanizer\n  - humanizer\n", "skills:\n  disabled:\n  - humanizer\n"])
def test_unrecognized_law_firm_config_fails_closed(fleet, text):
    fleet.lawfirm.write_text(text)
    out = pl(fleet).propose(fleet.root)
    assert not out["ok"] and "lawfirm" in out["message"]
    assert fleet.lawfirm.read_text() == text


# --------------------------------------------------------------------------- failure and rollback

def test_failed_later_add_restores_every_placement_input(fleet, monkeypatch):
    pid = propose(fleet)
    before = snapshot(fleet.root) | snapshot(fleet.tmp / ".config")
    real = subprocess.run
    calls = []

    def fail_second_add(argv, *args, **kwargs):
        calls.append(argv)
        if len(calls) == 2:
            raise subprocess.CalledProcessError(1, argv, stderr="later add failed")
        return real(argv, *args, **kwargs)

    monkeypatch.setattr(pl(fleet).subprocess, "run", fail_second_add)
    ok, out = approve(fleet, pid)
    assert not ok and "later add failed" in out
    assert len(calls) == 2
    assert snapshot(fleet.root) | snapshot(fleet.tmp / ".config") == before
    assert fleet.lawfirm.read_text() == LAWFIRM_CONFIG
    assert json.loads((fleet.root / "state" / "skills-sync.json").read_text()) == {"copies": {}}
    rec = json.loads((fleet.root / "plugin-data" / "advanced-skill-review" / "state.json").read_text())["placements"][pid]
    assert rec["status"] == "failed"
    assert not pl(fleet).decide(fleet.root, pid, "approve")[0]


def test_a_failed_guard_write_restores_the_config_and_does_not_report_success(fleet, monkeypatch):
    pid = propose(fleet)
    cfg_before, guard_before = fleet.lawfirm.read_bytes(), fleet.guard.read_bytes()
    real = pl(fleet)._write_atomic

    def flaky(path, data):
        if Path(path) == fleet.guard:
            raise OSError("disk full")
        return real(path, data)
    monkeypatch.setattr(pl(fleet), "_write_atomic", flaky)
    ok, out = approve(fleet, pid)
    assert not ok and "disk full" in out
    assert fleet.lawfirm.read_bytes() == cfg_before and fleet.guard.read_bytes() == guard_before
    rec = json.loads((fleet.root / "plugin-data" / "advanced-skill-review" / "state.json").read_text())["placements"][pid]
    assert rec["status"] == "failed"
    assert not pl(fleet).decide(fleet.root, pid, "approve")[0]


# --------------------------------------------------------------------------- no arbitrary commands or paths

def test_only_the_fixed_sync_add_command_runs(fleet, monkeypatch):
    calls = []
    real = subprocess.run

    def spy(argv, *a, **kw):
        calls.append([str(x) for x in argv])
        return real(argv, *a, **kw)
    monkeypatch.setattr(pl(fleet).subprocess, "run", spy)
    assert approve(fleet, propose(fleet))[0]
    sync = str(fleet.root / "scripts" / "skills_sync.py")
    assert len(calls) == 9
    for argv in calls:
        assert argv[1:3] == [sync, "add"] and argv[4] == REL and argv[5] == str(fleet.repo)
        assert argv[3] in {"root", *INCLUDED[1:]}


def test_ids_are_never_paths_and_the_tool_takes_nothing(fleet):
    for bad in ("../../etc/passwd", "", "x" * 40, "/tmp/x", "abc/../def"):
        ok, out = pl(fleet).decide(fleet.root, bad, "approve")
        assert not ok and "no pending placement" in out
    schema = fleet.plugin.PLACEMENT_SCHEMA
    assert schema["parameters"]["properties"] == {} and schema["parameters"]["additionalProperties"] is False
    assert set(fleet.plugin.ctx.tools) == {"skill_proposal_explain", "skill_placement_propose"}  # no tool can decide


# --------------------------------------------------------------------------- owner authentication and the digest

def cmd(fleet, text, source=None):
    return fleet.plugin._command(text, source=source)


def chat(user):
    return SimpleNamespace(platform=SimpleNamespace(value="telegram"), user_id=user)


def test_only_the_owner_decides_and_only_from_the_digest_profile(fleet):
    fleet.plugin.ctx.settings["owner_ids"] = ["42"]
    assert "Staged" in cmd(fleet, "placement propose", chat("42"))
    pid = pl(fleet).build(fleet.root)["digest"][:12]
    snap = snapshot(fleet.root) | snapshot(fleet.tmp / ".config")
    assert "Only the owner" in cmd(fleet, f"placement approve {pid}", chat("7"))
    assert "Only the owner" in cmd(fleet, f"placement approve {pid}", chat(""))
    fleet.plugin.ctx.profile_name = "lawfirm"
    assert "digest profile" in cmd(fleet, f"placement approve {pid}", chat("42"))
    assert "digest profile" in cmd(fleet, f"placement approve {pid}", None)
    assert snapshot(fleet.root) | snapshot(fleet.tmp / ".config") == snap
    fleet.plugin.ctx.profile_name = "default"
    assert "approved" in cmd(fleet, f"placement approve {pid}", chat("42")).lower()
    assert pl(fleet).resolve(fleet.root, "lawfirm")["loadable"]


def test_the_tool_stages_but_never_applies(fleet):
    out = json.loads(fleet.plugin.ctx.tools["skill_placement_propose"][2]({}))
    assert out["ok"] and out["id"]
    assert not pl(fleet).resolve(fleet.root, "lawfirm")["present"] and fleet.lawfirm.read_text() == LAWFIRM_CONFIG
    fleet.plugin.ctx.profile_name = "coding"
    assert not json.loads(fleet.plugin.ctx.tools["skill_placement_propose"][2]({}))["ok"]


def test_a_pending_placement_is_in_the_daily_digest_until_decided(fleet, monkeypatch):
    sent = []
    monkeypatch.setattr(fleet.plugin.actions, "send_telegram", lambda target, text, **_: sent.append(text) or (True, ""))
    pid = propose(fleet)
    pkg = pl(fleet).package_hash(fleet.repo)
    at = lambda day, hour: fleet.plugin._local(0).replace(year=2026, month=12, day=day, hour=hour, minute=5).timestamp()  # noqa: E731
    fleet.plugin.scan(fleet.root, now=at(9, 9))
    assert len(sent) == 1
    assert pid in sent[0] and pkg[:12] in sent[0] and "Humanizer placement" in sent[0] and f"placement show {pid}" in sent[0]
    assert approve(fleet, pid)[0]
    fleet.plugin.scan(fleet.root, now=at(10, 9))
    assert all("Humanizer placement" not in t for t in sent[1:])


def test_a_superseded_proposal_cannot_be_approved(fleet):
    first = propose(fleet)
    change_canonical_package(fleet)
    second = propose(fleet)
    assert first != second
    ok, out = approve(fleet, first)
    assert not ok and "superseded" in out
    assert approve(fleet, second)[0]


def test_the_status_command_shows_live_state_and_the_show_command_the_proposal(fleet):
    live = cmd(fleet, "placement status")
    assert live.count("\n") >= 15 and "lawfirm: absent" in live and "coding: absent" in live
    pid = propose(fleet)
    shown = cmd(fleet, f"placement show {pid}")
    assert "PROPOSED, not applied" in shown and "-  - humanizer" in shown
