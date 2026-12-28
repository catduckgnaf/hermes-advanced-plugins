"""The plugin's own HTTP calls: no redirect to another origin, a bounded response, and compaction never blocked."""
from __future__ import annotations

import importlib.util
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from support import typed_request

TOOLS = Path(__file__).resolve().parents[1] / "tools"


class Server:
    """A local HTTP server. ``location`` answers a POST with a redirect there; a GET always answers ``reply``."""

    def __init__(self, location="", reply=None):
        self.location, self.reply, self.seen = location, reply or {}, []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def _answer(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                outer.seen.append((self.command, self.path, self.headers.get("Authorization")))
                redirect = outer.location and self.command == "POST"
                body = b"" if redirect else json.dumps(outer.reply).encode()
                self.send_response(302 if redirect else 200)
                if redirect:
                    self.send_header("Location", outer.location)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            do_GET = do_POST = _answer

            def log_message(self, *_):
                pass

        self.http = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.http.server_port}"
        threading.Thread(target=self.http.serve_forever, daemon=True).start()

    def close(self):
        self.http.shutdown()
        self.http.server_close()


@pytest.fixture
def servers(monkeypatch):
    """(the configured endpoint, another origin it redirects to)"""
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    other = Server(reply={"data": [], "results": [], "choices": [{"message": {"content": '{"winner": "A"}'}}]})
    first = Server(location=other.url + "/taken")
    yield first, other
    first.close()
    other.close()


@pytest.fixture
def net(ac):
    import advanced_compression.net as net
    return net


def _tool(name):
    spec = importlib.util.spec_from_file_location(f"advanced_compression_tool_{name}", TOOLS / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_a_redirect_to_another_origin_is_refused(net, servers):
    first, other = servers
    with pytest.raises(net.NetError, match="another origin"):
        net.post_json(first.url + "/v1", {"a": 1}, 10, key="k3y")
    assert first.seen == [("POST", "/v1", "Bearer k3y")] and other.seen == []


def test_a_redirect_on_the_same_origin_is_followed(net, servers):
    first, _ = servers
    first.location, first.reply = "/moved", {"ok": True}
    assert net.post_json(first.url + "/v1", {"a": 1}, 10) == {"ok": True}
    assert [path for _, path, _ in first.seen] == ["/v1", "/moved"]


def test_a_default_port_is_the_same_origin(net):
    assert net._origin("https://Example.org/a") == net._origin("https://example.org:443/b")
    assert net._origin("https://example.org/") != net._origin("http://example.org/")


def test_a_response_over_the_limit_is_refused(net, servers, monkeypatch):
    _, other = servers
    other.reply = {"data": "x" * 200}
    monkeypatch.setattr(net, "MAX_RESPONSE_BYTES", 100)
    with pytest.raises(net.NetError, match="larger than 100 bytes"):
        net.post_json(other.url, {}, 10)
    monkeypatch.setattr(net, "MAX_RESPONSE_BYTES", 1000)
    assert net.post_json(other.url, {}, 10) == other.reply


def test_a_refused_embedder_or_reranker_never_blocks_the_selection(ac, servers):
    first, other = servers
    settings = {"embedding": True, "owner_embedding_url": first.url, "rerank": True, "owner_rerank_url": first.url}
    req = ac.request.parse(typed_request())
    errors = {}
    assert ac.evidence.select(req, ac.evidence.embedder(settings), errors=errors) == []
    assert "another origin" in errors["embedding"]
    errors = {}
    picked = ac.evidence.select(req, lambda texts: [[1.0, 0.0] for _ in texts],
                                rerank=ac.evidence.reranker(settings), errors=errors)
    assert picked and "another origin" in errors["rerank"]
    assert [path for _, path, _ in first.seen] == ["/embeddings", "/rerank"] and other.seen == []


def test_the_judge_tool_keeps_its_key_on_the_configured_origin(servers, tmp_path, monkeypatch):
    first, other = servers
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("JUDGE_KEY", "k3y")
    Path("corpus.json").write_text(json.dumps([{"id": "c1", "messages": typed_request()}]))
    for tag in ("cand", "ref"):
        Path(f"res_cc_{tag}.jsonl").write_text(json.dumps({"id": "c1", "content": f"summary {tag}"}) + "\n")
    monkeypatch.setattr(sys, "argv", ["pair_judge.py", "cand", "ref", "corpus.json", "--base", first.url,
                                      "--model", "judge", "--key-env", "JUDGE_KEY", "--timeout", "10"])
    assert _tool("pair_judge").main() == 0
    row = json.loads(Path("pair_cand_vs_ref_judge.jsonl").read_text())
    assert "another origin" in row["error"]
    assert first.seen == [("POST", "/chat/completions", "Bearer k3y")] and other.seen == []


def test_the_corpus_tool_keeps_its_key_on_the_configured_origin(ac, servers, tmp_path, monkeypatch):
    first, other = servers
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("LOCAL_KEY", "k3y")
    Path("corpus.json").write_text(json.dumps([{"id": "c1", "messages": typed_request()}]))
    monkeypatch.setattr(sys, "argv", ["eval_corpus.py", "t", "corpus.json", "hybrid", "--base", first.url,
                                      "--key-env", "LOCAL_KEY", "--timeout", "10"])
    tool = _tool("eval_corpus")
    monkeypatch.setattr(tool, "load_plugin", lambda: ac.pipeline)
    assert tool.main() == 0
    assert "error" in json.loads(Path("res_cc_t.jsonl").read_text())
    assert first.seen and set(first.seen) == {("POST", "/chat/completions", "Bearer k3y")} and other.seen == []
