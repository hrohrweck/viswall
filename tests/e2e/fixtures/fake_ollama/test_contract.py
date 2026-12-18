"""Contract test: the fake Ollama must speak exactly the protocol the viswall
api-gateway's OllamaProvider consumes, and nothing the gateway does not use.

Protocol evidence (against this worktree):
- POST {base_url}/api/chat with body {"model", "messages", "stream": false,
  "options": {"temperature", "num_predict"}} and NO auth headers --
  shared/llm_client.py:224-235 (OllamaProvider.chat).
- The gateway reads ONLY response["message"]["content"] (a string) and calls
  response.raise_for_status() first -- shared/llm_client.py:236-238.
- classify() prepends a fixed system message and expects the content to be
  JSON {"category", "confidence", "reason"}; _parse_json_response strips
  markdown fences, requires "category", defaults confidence to 0.5 (clamped
  to [0, 1]) and reason to "No reason provided" (truncated to 200 chars) --
  shared/llm_client.py:64-81 and 273-295.
- GET {base_url}/api/tags -> {"models": [{"name", "size", "model"}]}; the
  gateway maps m["name"] to the model id -- shared/llm_client.py:244-258.
- Default classification categories: important, newsletter, promotional,
  social, spam, phishing, legitimate -- services/api-gateway/mail_classifier.py:21-29.
- Prompt shape ("Analyze this email ... - From: ... - Subject: ... - Body
  preview: ...") -- services/api-gateway/mail_classifier.py:70-102.
- The compose stack pulls model "qwen3.5:9b" -- deployments/docker/docker-compose.yml:383-384.

Run: tests/e2e/.venv/bin/pytest tests/e2e/fixtures/fake_ollama -v
No docker required except for the @pytest.mark.docker test, which builds the
image and issues one real containerized request (skips with a reason when
the docker CLI or daemon is unavailable).
"""

import importlib
import json
import os
import shutil
import socket
import subprocess
import threading
import time
import uuid

import httpx
import pytest

FIXTURE_DIR = os.path.dirname(os.path.abspath(__file__))

# The gateway's default classification categories
# (services/api-gateway/mail_classifier.py:21-29).
DEFAULT_CATEGORIES = [
    "important",
    "newsletter",
    "promotional",
    "social",
    "spam",
    "phishing",
    "legitimate",
]

# The model the E2E stack configures (deployments/docker/docker-compose.yml:383).
E2E_MODEL = "qwen3.5:9b"

# System message from BaseLLMProvider.classify (shared/llm_client.py:74).
SYSTEM_MESSAGE = "You are an email classification assistant. Respond only with valid JSON."


def build_prompt(subject: str, sender: str, body_preview: str) -> str:
    """Mirror of mail_classifier._build_prompt (mail_classifier.py:80-101)."""
    prompt = (
        "Analyze this email and classify it into exactly one of the following "
        f"categories: {', '.join(DEFAULT_CATEGORIES)}.\n\nEmail details:\n"
        f"- From: {sender}\n- Subject: {subject}\n"
    )
    if body_preview:
        prompt += f"- Body preview: {body_preview[:1500]}\n"
    prompt += (
        'Respond ONLY with a JSON object in this exact format:\n'
        '{"category": "one_of_the_categories", "confidence": 0.95, '
        '"reason": "Brief explanation of why this category was chosen"}\n'
    )
    return prompt


def gateway_chat_request(subject: str, sender: str, body_preview: str) -> dict:
    """The exact payload OllamaProvider.chat POSTs (shared/llm_client.py:226-234),
    with classify()'s message pair (shared/llm_client.py:73-79)."""
    return {
        "model": E2E_MODEL,
        "messages": [
            {"role": "system", "content": SYSTEM_MESSAGE},
            {"role": "user", "content": build_prompt(subject, sender, body_preview)},
        ],
        "stream": False,
        "options": {"temperature": 0.1, "num_predict": 200},
    }


def parse_classification(content: str) -> dict:
    """Replicates _parse_json_response (shared/llm_client.py:273-295): what the
    gateway does with message.content. Raises (test fails) where the gateway
    would raise LLMProviderError."""
    if "```json" in content:
        content = content.split("```json")[1].split("```")[0].strip()
    elif "```" in content:
        content = content.split("```")[1].split("```")[0].strip()
    parsed = json.loads(content)
    assert "category" in parsed, "gateway rejects responses without 'category'"
    return {
        "category": str(parsed["category"]).lower().strip(),
        "confidence": float(parsed.get("confidence", 0.5)),
        "reason": str(parsed.get("reason", "No reason provided"))[:200],
    }


@pytest.fixture(scope="module")
def server_url():
    """Run the server in-process on an ephemeral port.

    FAKE_OLLAMA_APP overrides the module providing make_server(host, port);
    it exists to demonstrate this contract failing against a wrong-protocol
    stub before it passes against app.py.
    """
    module = importlib.import_module(os.environ.get("FAKE_OLLAMA_APP", "app"))
    httpd = module.make_server("127.0.0.1", 0)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    httpd.server_close()


class TestChatContract:
    def test_message_content_is_gateway_parseable_json(self, server_url):
        request = gateway_chat_request(
            "Your invoice is due",
            "billing@vendor.example",
            "Please pay invoice #42 by Friday.",
        )
        response = httpx.post(f"{server_url}/api/chat", json=request, timeout=10.0)
        assert response.status_code == 200, "gateway calls raise_for_status() first"
        data = response.json()
        content = data["message"]["content"]  # the ONLY field read (llm_client.py:238)
        assert isinstance(content, str)
        classification = parse_classification(content)
        assert classification["category"] in DEFAULT_CATEGORIES
        assert 0.0 <= classification["confidence"] <= 1.0
        assert len(classification["reason"]) > 0

    def test_error_shape_is_json(self, server_url):
        """Malformed bodies must not hang or return non-JSON (httpx .json())."""
        response = httpx.post(
            f"{server_url}/api/chat",
            content=b"not json",
            headers={"Content-Type": "application/json"},
            timeout=10.0,
        )
        assert 400 <= response.status_code < 500
        response.json()  # must be a JSON error body, not HTML


# The fake's documented keyword -> category mapping: first rule whose keyword
# appears (case-insensitive) in the concatenated message text wins; no match
# -> "legitimate". See the KEYWORD_RULES table in app.py.
KEYWORD_CASES = [
    ("Verify your account immediately", "security@paypa1.example",
     "Click the link to confirm your password.", "phishing"),
    ("YOU HAVE WON the lottery!", "winner@spam.example",
     "Claim your free money now.", "spam"),
    ("This Week in Tech: newsletter digest", "news@corp.example",
     "You subscribed to this weekly digest.", "newsletter"),
    ("Black Friday sale - 50% off", "deals@shop.example",
     "Limited time special offer.", "promotional"),
    ("Alice mentioned you on ChatApp", "notify@social.example",
     "Alice tagged you in a photo.", "social"),
    ("Invoice #123 payment due", "billing@vendor.example",
     "Your invoice for the servers is due; renewal notice attached.", "important"),
    ("Lunch on Tuesday?", "colleague@example.com",
     "Want to grab lunch?", "legitimate"),
]


@pytest.mark.parametrize(
    "subject,sender,body,expected",
    KEYWORD_CASES,
    ids=[c[0].replace(" ", "_")[:32] for c in KEYWORD_CASES],
)
def test_keyword_mapping(subject, sender, body, expected, server_url):
    request = gateway_chat_request(subject, sender, body)
    response = httpx.post(f"{server_url}/api/chat", json=request, timeout=10.0)
    assert response.status_code == 200
    classification = parse_classification(response.json()["message"]["content"])
    assert classification["category"] == expected


def test_chat_determinism_byte_identical(server_url):
    request = gateway_chat_request(
        "Meeting moved to 15:00", "boss@example.com", "The deadline for the report moved."
    )
    r1 = httpx.post(f"{server_url}/api/chat", json=request, timeout=10.0)
    r2 = httpx.post(f"{server_url}/api/chat", json=request, timeout=10.0)
    assert r1.status_code == 200 and r2.status_code == 200
    assert r1.content == r2.content, "same request must give byte-identical response"
    # and the response must still depend on the input, not be a constant:
    other = httpx.post(
        f"{server_url}/api/chat",
        json=gateway_chat_request("Lunch?", "a@example.com", "hi"),
        timeout=10.0,
    )
    assert other.status_code == 200
    assert r1.content != other.content


class TestTagsContract:
    def test_tags_lists_models_in_gateway_shape(self, server_url):
        response = httpx.get(f"{server_url}/api/tags", timeout=10.0)
        assert response.status_code == 200
        models = response.json()["models"]
        names = [m["name"] for m in models]  # KeyError == contract violation (llm_client.py:252)
        assert E2E_MODEL in names
        for m in models:
            assert isinstance(m.get("size"), int)  # gateway maps m.get("size")

    def test_tags_determinism_byte_identical(self, server_url):
        r1 = httpx.get(f"{server_url}/api/tags", timeout=10.0)
        r2 = httpx.get(f"{server_url}/api/tags", timeout=10.0)
        assert r1.content == r2.content


def test_health(server_url):
    response = httpx.get(f"{server_url}/health", timeout=10.0)
    assert response.status_code == 200


@pytest.mark.docker
def test_docker_image_build_and_serve():
    docker = shutil.which("docker")
    if not docker:
        pytest.skip("docker CLI not found on PATH")
    probe = subprocess.run([docker, "info"], capture_output=True, timeout=60)
    if probe.returncode != 0:
        reason = probe.stderr.decode(errors="replace").strip().splitlines()[-1:] or ["unknown"]
        pytest.skip(f"docker daemon unavailable: {reason[0]}")

    image = "viswall-e2e-fake-ollama"
    build = subprocess.run(
        ["docker", "build", "-t", image, FIXTURE_DIR],
        capture_output=True,
        timeout=900,
    )
    assert build.returncode == 0, (
        "docker build failed:\n" + build.stderr.decode(errors="replace")[-2000:]
    )

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        host_port = sock.getsockname()[1]
    container_name = f"fake-ollama-test-{uuid.uuid4().hex[:8]}"
    run = subprocess.run(
        [
            docker, "run", "-d", "--rm", "--name", container_name,
            "-p", f"127.0.0.1:{host_port}:11434", image,
        ],
        capture_output=True,
        timeout=60,
    )
    assert run.returncode == 0, (
        "docker run failed:\n" + run.stderr.decode(errors="replace")[-2000:]
    )
    try:
        deadline = time.monotonic() + 30
        last_error = None
        while time.monotonic() < deadline:
            try:
                if httpx.get(f"http://127.0.0.1:{host_port}/health", timeout=2.0).status_code == 200:
                    break
            except httpx.HTTPError as exc:
                last_error = exc
            time.sleep(0.2)
        else:
            pytest.fail(f"container never became healthy: {last_error}")

        request = gateway_chat_request(
            "Verify your account", "security@paypa1.example", "Click the link now."
        )
        response = httpx.post(
            f"http://127.0.0.1:{host_port}/api/chat", json=request, timeout=10.0
        )
        assert response.status_code == 200
        classification = parse_classification(response.json()["message"]["content"])
        assert classification["category"] == "phishing"
    finally:
        subprocess.run(
            [docker, "rm", "-f", container_name], capture_output=True, timeout=60
        )
