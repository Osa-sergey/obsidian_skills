"""Local HTTP stub servers for offline end-to-end tests of LM Studio
(/v1/embeddings, /v1/chat/completions) and Obsidian Omnisearch (/search).

Binds to 127.0.0.1:0 (OS-assigned free port) in a daemon thread so both
in-process library tests and subprocess CLI tests exercise real stdlib
urllib HTTP requests with zero external services or network access.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable, Dict, List, Optional, Tuple


def deterministic_embed(text: str, dim: int = 16) -> List[float]:
    """Hash tokens into a normalized float vector so semantically overlapping
    texts genuinely score higher under cosine similarity than unrelated texts."""
    vec = [0.0] * dim
    tokens = re.findall(r"\w+", text.lower())
    if not tokens:
        vec[0] = 1.0
        return vec
    for tok in tokens:
        digest = hashlib.sha256(tok.encode("utf-8")).digest()
        bucket = int.from_bytes(digest[:4], "big") % dim
        sign = 1.0 if (digest[4] & 1) == 0 else -1.0
        vec[bucket] += sign
    norm = math.sqrt(sum(v * v for v in vec))
    if norm == 0.0:
        vec[0] = 1.0
        return vec
    return [round(v / norm, 6) for v in vec]


class StubState:
    def __init__(self, dim: int = 16):
        self.dim = dim
        self.require_api_key: str = ""
        self.embed_error: Optional[Tuple[int, str]] = None
        self.embed_bad_json: bool = False
        self.embed_missing_data: bool = False
        self.embed_reverse_order: bool = False
        self.chat_error: Optional[Tuple[int, str]] = None
        self.chat_bad_json: bool = False
        self.chat_missing_choices: bool = False
        self.chat_fail_on: Optional[Callable[[str], bool]] = None
        self.omnisearch_error: Optional[Tuple[int, str]] = None
        self.omnisearch_bad_json: bool = False
        self.omnisearch_hits: List[dict] = []
        self.embed_requests: List[dict] = []
        self.chat_requests: List[dict] = []
        self.omnisearch_queries: List[str] = []


class LocalServicesStub:
    """One local ThreadingHTTPServer speaking OpenAI-compatible LM Studio
    endpoints AND Omnisearch's GET /search?q=... endpoint."""

    def __init__(self, dim: int = 16):
        self.state = StubState(dim=dim)
        state = self.state

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):  # noqa: A002
                return

            def _send_json(self, code: int, payload) -> None:
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _send_raw(self, code: int, body: str) -> None:
                raw = body.encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "text/plain")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _check_auth(self) -> bool:
                if not state.require_api_key:
                    return True
                expected = f"Bearer {state.require_api_key}"
                if self.headers.get("Authorization") != expected:
                    self._send_raw(401, "unauthorized")
                    return False
                return True

            def do_GET(self):  # noqa: N802
                parsed = urllib.parse.urlparse(self.path)
                if parsed.path != "/search":
                    self._send_raw(404, "not found")
                    return
                qs = urllib.parse.parse_qs(parsed.query)
                query = qs.get("q", [""])[0]
                state.omnisearch_queries.append(query)
                if state.omnisearch_error:
                    code, msg = state.omnisearch_error
                    self._send_raw(code, msg)
                    return
                if state.omnisearch_bad_json:
                    self._send_raw(200, "{not-valid-json")
                    return
                q_low = query.lower()
                matched = []
                for h in state.omnisearch_hits:
                    haystack = " ".join(
                        str(h.get(k, "")) for k in ("basename", "path", "excerpt", "match_terms")
                    ).lower()
                    if not q_low or q_low in haystack or any(w in haystack for w in q_low.split()):
                        matched.append({k: v for k, v in h.items() if k != "match_terms"})
                self._send_json(200, matched)

            def do_POST(self):  # noqa: N802
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length).decode("utf-8")
                payload = json.loads(raw) if raw else {}

                if self.path == "/v1/embeddings":
                    state.embed_requests.append(payload)
                    if not self._check_auth():
                        return
                    if state.embed_error:
                        code, msg = state.embed_error
                        self._send_raw(code, msg)
                        return
                    if state.embed_bad_json:
                        self._send_raw(200, "not-json")
                        return
                    if state.embed_missing_data:
                        self._send_json(200, {"model": payload.get("model", "stub")})
                        return
                    inputs = payload.get("input", [])
                    items = [
                        {"index": i, "embedding": deterministic_embed(t, dim=state.dim)}
                        for i, t in enumerate(inputs)
                    ]
                    if state.embed_reverse_order:
                        items.reverse()
                    self._send_json(200, {"model": payload.get("model", "stub"), "data": items})
                    return

                if self.path == "/v1/chat/completions":
                    state.chat_requests.append(payload)
                    if not self._check_auth():
                        return
                    if state.chat_error:
                        code, msg = state.chat_error
                        self._send_raw(code, msg)
                        return
                    if state.chat_bad_json:
                        self._send_raw(200, "not-json")
                        return
                    if state.chat_missing_choices:
                        self._send_json(200, {"id": "empty"})
                        return
                    user_msg = payload["messages"][0]["content"]
                    if state.chat_fail_on and state.chat_fail_on(user_msg):
                        self._send_raw(500, "injected summarizer failure")
                        return
                    # Extract the source texts after "Тексты:\n" if using the default prompt
                    marker = "Тексты:\n"
                    body = user_msg.split(marker, 1)[1] if marker in user_msg else user_msg
                    body = body.rsplit("\n\nРезюме:", 1)[0].strip()
                    compact = " ".join(body.split())[:160]
                    self._send_json(
                        200,
                        {"choices": [{"message": {"content": f"SUMMARY: {compact}"}}]},
                    )
                    return

                self._send_raw(404, "not found")

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.host = "127.0.0.1"
        self.port = self._server.server_address[1]
        self._thread = threading.Thread(
            target=self._server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
        )
        self._thread.start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2.0)

    def __enter__(self) -> "LocalServicesStub":
        return self

    def __exit__(self, *args) -> None:
        self.close()
