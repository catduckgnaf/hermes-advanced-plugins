"""One JSON POST for the plugin's own HTTP calls (evidence endpoints and the eval tools). Stdlib only, no package
imports, so the tools can load this file by path.

Transcript excerpts and, in the tools, an API key go out here. ``urllib`` follows a redirect to any host and keeps
the ``Authorization`` header, so a redirect that leaves the configured origin is refused. A response is read up to
``MAX_RESPONSE_BYTES``. Both raise ``NetError``; callers treat it like any other failed request.
"""
from __future__ import annotations

import json
import urllib.parse
import urllib.request
from typing import Any

MAX_RESPONSE_BYTES = 20 * 1024 * 1024
_PORTS = {"http": 80, "https": 443}


class NetError(RuntimeError):
    pass


def _origin(url: str) -> tuple[str, str, int | None]:
    p = urllib.parse.urlsplit(url)
    scheme = p.scheme.lower()
    return scheme, (p.hostname or "").lower(), p.port or _PORTS.get(scheme)


class _SameOrigin(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if _origin(req.full_url) != _origin(newurl):
            raise NetError("the endpoint redirected to another origin; refused")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_OPENER = urllib.request.build_opener(_SameOrigin())


def post_json(url: str, body: dict[str, Any], timeout: float, key: str = "") -> Any:
    headers = {"Content-Type": "application/json", **({"Authorization": f"Bearer {key}"} if key else {})}
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers=headers)
    with _OPENER.open(req, timeout=timeout) as resp:
        raw = resp.read(MAX_RESPONSE_BYTES + 1)
    if len(raw) > MAX_RESPONSE_BYTES:
        raise NetError(f"the endpoint's response is larger than {MAX_RESPONSE_BYTES} bytes; refused")
    return json.loads(raw)
