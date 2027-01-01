"""Fixtures: a throwaway Hermes root with one profile, real core cron code on sys.path (HERMES_AGENT_REPO,
default ~/.hermes/hermes-agent) writing real incidents and executions, the plugin loaded as a package with
a fake context, and every ``hermes`` command captured instead of run."""
from __future__ import annotations

import contextlib
import importlib.util
import json
import os
import sqlite3
import sys
from pathlib import Path

import pytest

CORE = Path(os.environ.get("HERMES_AGENT_REPO", "~/.hermes/hermes-agent")).expanduser()
if str(CORE) not in sys.path:
    sys.path.insert(0, str(CORE))
ROOT = Path(__file__).resolve().parents[1]
sys.path[:] = [p for p in sys.path if Path(p or ".").resolve() != ROOT]


class _RootIsNotATestPackage:
    @pytest.hookimpl(tryfirst=True)
    def pytest_collect_directory(self, path, parent):
        return pytest.Dir.from_parent(parent, path=path) if Path(path).resolve() == ROOT else None


def pytest_configure(config):
    if not config.pluginmanager.has_plugin("advanced-cron-root"):
        config.pluginmanager.register(_RootIsNotATestPackage(), "advanced-cron-root")


class FakeCtx:
    def __init__(self, settings):
        self.settings, self.hooks, self.commands, self.cli = settings, {}, {}, {}
        self.plugins, self.answers, self.questions = {"advanced-clarify", "advanced-inbox"}, [], []

    def get_config(self, key, default=None):
        return self.settings.get(key, default)

    def has_plugin(self, name):
        return name in self.plugins

    def register_hook(self, name, cb, **_):
        self.hooks[name] = cb

    def register_command(self, name, handler, **_):
        self.commands[name] = handler

    def register_cli_command(self, name, help, setup_fn, handler_fn=None, **_):
        self.cli[name] = (setup_fn, handler_fn)

    def ask_choice(self, question, choices):
        self.questions.append((question, choices))
        return self.answers.pop(0) if self.answers else None


class Runner:
    """Stands in for ``hermes``: records argv, answers ``clarify list --json`` from ``rows``."""

    def __init__(self):
        self.calls, self.rows, self.fail, self.cards = [], {}, set(), {}
        self.homes = {}  # {profile: home}: `cron incidents ack` closes the row there, as Hermes does
        self.notify_out = "ok"  # what `hermes advanced-inbox notify` prints: inbox, telegram or inbox+telegram

    def __call__(self, *args, timeout=120):
        self.calls.append(list(args))
        if args[:2] == ("advanced-inbox", "notify") and "advanced-inbox" not in self.fail:
            return True, self.notify_out
        if args[0] == "-p" and args[2:5] == ("cron", "incidents", "ack") and "-p" not in self.fail:
            with contextlib.closing(sqlite3.connect(self.homes[args[1]] / "cron" / "executions.db")) as db, db:
                db.execute("UPDATE cron_incidents SET state='closed' WHERE id=?", (args[5],))
        if args[:2] == ("clarify", "list"):
            return True, json.dumps(list(self.rows.values()))
        if args[:2] == ("kanban", "show"):
            status = self.cards.get(args[2])
            return (True, json.dumps({"task": {"id": args[2], "status": status}})) if status \
                else (False, f"no such task: {args[2]}")
        return (args[0] not in self.fail), "t_abc123" if args[:2] == ("kanban", "create") else "ok"

    def named(self, *prefix):
        return [c for c in self.calls if c[:len(prefix)] == list(prefix)
                or c[2:2 + len(prefix)] == list(prefix)]


@pytest.fixture
def hermes(tmp_path, monkeypatch):
    root = tmp_path / ".hermes"
    prof = root / "profiles" / "shop"
    for home in (root, prof):
        (home / "cron").mkdir(parents=True)
    monkeypatch.setenv("HERMES_HOME", str(root))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("ADVANCED_CRON_DIR", raising=False)
    return root, prof


@pytest.fixture
def ledger(hermes, monkeypatch):
    """Write through core's own cron.incidents / cron.executions into a given home's executions.db."""
    from cron import executions, incidents

    class Ledger:
        def use(self, home):
            monkeypatch.setattr(executions, "EXECUTIONS_FILE", Path(home) / "cron" / "executions.db")

        def fail(self, home, job_id, error):
            self.use(home)
            return incidents.upsert_incident(job_id, error)[0]

        def succeed(self, home, job_id):
            self.use(home)
            rec = executions.create_execution(job_id, source="test")
            executions.finish_execution(rec["id"], success=True)
            incidents.close_incidents_for_recovered_job(job_id)

        def ack(self, home, incident_id):
            self.use(home)
            incidents.ack_incident(incident_id)

    return Ledger()


@pytest.fixture
def plugin(hermes, monkeypatch):
    name = f"advanced_cron_{id(hermes)}"
    spec = importlib.util.spec_from_file_location(name, ROOT / "__init__.py", submodule_search_locations=[str(ROOT)])
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    ctx = FakeCtx({})
    ctx.profile_name = "shop"
    mod.register(ctx)
    mod.ctx, mod.runner = ctx, Runner()
    mod.runner.homes = {"default": hermes[0], "shop": hermes[1]}
    monkeypatch.setattr(mod, "run", mod.runner)
    yield mod
    sys.modules.pop(name, None)
