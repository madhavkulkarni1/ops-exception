"""Authenticated, narrow Ollama OpenAI-compatible proxy for Cloudflare Tunnel.

Expose this proxy, not Ollama's port 11434. Only POST /v1/chat/completions and /api/embed
are forwarded, and every request must carry the configured Bearer token.
"""
from __future__ import annotations

import hmac
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

HOST = "127.0.0.1"
PORT = int(os.getenv("OLLAMA_PROXY_PORT", "11435"))
OLLAMA_URL = os.getenv(
    "OLLAMA_CHAT_COMPLETIONS_URL",
    "http://127.0.0.1:11434/v1/chat/completions",
)
TOKEN = os.getenv("OLLAMA_PROXY_TOKEN", "")
MAX_BODY = 2 * 1024 * 1024


class Handler(BaseHTTPRequestHandler):
    server_version = "LocalOllamaProxy/1.0"

    def _json(self, status: int, payload: dict) -> None:
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        if self.path == "/health":
            self._json(200, {"status": "ok"})
        else:
            self._json(404, {"error": "not_found"})

    def do_POST(self) -> None:
        allowed_paths = {
            "/v1/chat/completions": os.getenv(
                "OLLAMA_CHAT_COMPLETIONS_URL",
                "http://127.0.0.1:11434/v1/chat/completions",
            ),
            "/api/embed": os.getenv(
                "OLLAMA_EMBED_URL",
                "http://127.0.0.1:11434/api/embed",
            ),
        }
        upstream_url = allowed_paths.get(self.path)
        if upstream_url is None:
            self._json(404, {"error": "not_found"})
            return
        if not TOKEN:
            self._json(503, {"error": "proxy token is not configured"})
            return
        supplied = self.headers.get("Authorization", "")
        expected = f"Bearer {TOKEN}"
        if not hmac.compare_digest(supplied, expected):
            self._json(401, {"error": "unauthorized"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self._json(400, {"error": "invalid_content_length"})
            return
        if length < 1 or length > MAX_BODY:
            self._json(413, {"error": "request_body_too_large_or_empty"})
            return
        body = self.rfile.read(length)
        try:
            parsed = json.loads(body)
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._json(400, {"error": "invalid_json"})
            return
        if not isinstance(parsed, dict):
            self._json(400, {"error": "invalid_request"})
            return
        # Keep chat requests non-streaming; Ollama's embed API is non-streaming.
        if self.path == "/v1/chat/completions":
            parsed["stream"] = False
        request = Request(
            upstream_url,
            data=json.dumps(parsed).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urlopen(request, timeout=90) as response:
                data = response.read(MAX_BODY + 1)
                if len(data) > MAX_BODY:
                    self._json(502, {"error": "upstream_response_too_large"})
                    return
                self.send_response(response.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
        except HTTPError as exc:
            data = exc.read(MAX_BODY)
            self.send_response(exc.code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except (URLError, TimeoutError, OSError):
            self._json(502, {"error": "ollama_unavailable"})

    def log_message(self, fmt: str, *args: object) -> None:
        # Avoid logging request headers, prompt content, or credentials.
        print(f"[ollama-proxy] {self.address_string()} {fmt % args}")


if __name__ == "__main__":
    print(f"Authenticated Ollama proxy listening on http://{HOST}:{PORT}")
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
