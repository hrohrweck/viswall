#!/usr/bin/env python3
"""Deterministic fake Ollama server for the viswall E2E suite.

Speaks exactly the Ollama API subset the api-gateway's OllamaProvider
consumes (shared/llm_client.py) — nothing more:

- POST /api/chat  (shared/llm_client.py:224-238): body {"model", "messages",
  "stream", "options"}; the gateway reads ONLY response["message"]["content"]
  and expects it to be a JSON classification object, parsed by
  _parse_json_response (shared/llm_client.py:273-295) into
  {"category", "confidence", "reason"}.
- GET /api/tags   (shared/llm_client.py:247-258): {"models": [{"name",
  "size", "model", ...}]}; the gateway maps m["name"] to the model id.
- GET /health: E2E readiness probe (not part of the Ollama API).

Deterministic keyword -> category mapping. The gateway's default categories
are important, newsletter, promotional, social, spam, phishing, legitimate
(services/api-gateway/mail_classifier.py:21-29). The classification text is
the email payload of the user message — the "- From:", "- Subject:" and
"- Body preview:" lines the prompt embeds (mail_classifier.py:82-87) — NOT
the whole prompt: the boilerplate itself lists every category name
("...categories: important, newsletter, promotional, ..."), so scanning it
would make the "newsletter" rule match every single email. Rules are
evaluated in the fixed order below; the first rule whose keyword appears
(case-insensitive substring) in the email text wins; no match ->
"legitimate":

  phishing    <- verify your account | account suspended | click the link |
                 confirm your password | unexpected login | unlock your account
  spam        <- viagra | lottery | you have won | free money | casino |
                 no credit check
  newsletter  <- newsletter | weekly digest | this week in | you subscribed to |
                 unsubscribe
  promotional <- sale | discount | % off | special offer | limited time |
                 black friday
  social      <- invited you | tagged you | mentioned you | new follower |
                 friend request
  important   <- invoice | payment due | meeting | deadline | action required |
                 renewal notice | server alert

A keyword match yields confidence 0.95 with the matched keyword in the
reason; the default yields confidence 0.5. Every response field is a pure
function of the request (fixed created_at, fixed sizes), so the same request
always produces a byte-identical response body.

Standalone: python3 app.py --port 11434
"""

import argparse
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# Fixed values so responses stay byte-identical across calls and restarts.
FIXED_TIMESTAMP = "2026-01-01T00:00:00Z"
MODEL_NAME = "qwen3.5:9b"  # the model deployments/docker/docker-compose.yml:383 pulls
MODELS = [
    {
        "name": MODEL_NAME,
        "model": MODEL_NAME,
        "digest": "fake-ollama-fixed-digest",
        "size": 5808936192,
        "modified_at": FIXED_TIMESTAMP,
        "details": {"family": "qwen", "parameter_size": "9B"},
    }
]

KEYWORD_RULES = (
    ("phishing", ("verify your account", "account suspended", "click the link",
                  "confirm your password", "unexpected login", "unlock your account")),
    ("spam", ("viagra", "lottery", "you have won", "free money", "casino",
              "no credit check")),
    ("newsletter", ("newsletter", "weekly digest", "this week in",
                    "you subscribed to", "unsubscribe")),
    ("promotional", ("sale", "discount", "% off", "special offer",
                     "limited time", "black friday")),
    ("social", ("invited you", "tagged you", "mentioned you", "new follower",
                "friend request")),
    ("important", ("invoice", "payment due", "meeting", "deadline",
                   "action required", "renewal notice", "server alert")),
)
DEFAULT_CATEGORY = "legitimate"


# Prompt lines that carry the email payload (mail_classifier.py:82-87).
EMAIL_LINE_PREFIXES = ("- From: ", "- Subject: ", "- Body preview: ")


def email_text(messages) -> str:
    """Extract the email payload ("- From:/- Subject:/- Body preview:" lines)
    from the user message; see module docstring for why only these lines."""
    lines = []
    for message in messages:
        if not isinstance(message, dict) or message.get("role") != "user":
            continue
        for line in str(message.get("content", "")).splitlines():
            stripped = line.strip()
            if stripped.startswith(EMAIL_LINE_PREFIXES):
                lines.append(stripped)
    return "\n".join(lines)


def classification_json(text: str) -> str:
    """Apply the keyword rules to the message text; return the JSON string
    that message.content must carry (see module docstring for the mapping)."""
    lowered = text.lower()
    for category, keywords in KEYWORD_RULES:
        for keyword in keywords:
            if keyword in lowered:
                return json.dumps({
                    "category": category,
                    "confidence": 0.95,
                    "reason": f"fake-ollama keyword rule '{keyword}' matched category '{category}'",
                })
    return json.dumps({
        "category": DEFAULT_CATEGORY,
        "confidence": 0.5,
        "reason": f"fake-ollama: no keyword rule matched, defaulted to '{DEFAULT_CATEGORY}'",
    })


def chat_body(request: dict) -> dict:
    """Build the Ollama /api/chat response for a request body."""
    return {
        "model": str(request.get("model", MODEL_NAME)),
        "created_at": FIXED_TIMESTAMP,
        "message": {"role": "assistant", "content": classification_json(email_text(request.get("messages") or []))},
        "done": True,
        "done_reason": "stop",
    }


class FakeOllamaHandler(BaseHTTPRequestHandler):
    server_version = "FakeOllama/1.0"

    def _send_json(self, code: int, payload: dict) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        if self.path == "/health":
            self._send_json(200, {"status": "ok"})
        elif self.path == "/api/tags":
            self._send_json(200, {"models": MODELS})
        else:
            self._send_json(404, {"error": f"unknown path: {self.path}"})

    def do_POST(self) -> None:
        if self.path != "/api/chat":
            self._send_json(404, {"error": f"unknown path: {self.path}"})
            return
        length = int(self.headers.get("Content-Length", "0") or 0)
        raw = self.rfile.read(length) if length > 0 else b""
        try:
            request = json.loads(raw) if raw else {}
        except (ValueError, UnicodeDecodeError):
            self._send_json(400, {"error": "request body is not valid JSON"})
            return
        if not isinstance(request, dict):
            self._send_json(400, {"error": "request body must be a JSON object"})
            return
        self._send_json(200, chat_body(request))


def make_server(host: str, port: int) -> ThreadingHTTPServer:
    return ThreadingHTTPServer((host, port), FakeOllamaHandler)


def main() -> None:
    parser = argparse.ArgumentParser(description="Deterministic fake Ollama server")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=11434)
    args = parser.parse_args()
    server = make_server(args.host, args.port)
    print(f"fake-ollama listening on {args.host}:{args.port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
