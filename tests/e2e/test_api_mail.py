"""Mail API tests (capability mail): domain/user CRUD, DKIM material,
and the LLM classification wiring against the deterministic fake-ollama.

The runner wires the gateway's OLLAMA_URL to the fake-ollama service
(deployments/docker/docker-compose.e2e.yml); the fake maps email payload
keywords to fixed categories (tests/e2e/fixtures/fake_ollama/app.py):
"invoice"/"payment due" -> important (deliver), "verify your account" ->
phishing (reject), no match -> legitimate (0.5). The provider-test
endpoint proves that wiring live through the gateway.

The classification endpoints themselves (POST /mail/domains/{id}/classify
and /mail/classify-inbound) are currently broken by a lazy-relationship
loading defect in shared/llm_client.py (MissingGreenlet under the async
session) - those tests pin today's 500 behavior with the deterministic
fix-forward expectations documented inline.

This module pins a dead "mail" agent endpoint for its whole duration:
the runner never wires an agent_endpoints["mail"] entry, so the
gateway's Exim reload dispatches would fall back to the instance
api_endpoint (a wildcard-DNS public IP on this host - a 30s hang per
dispatch; see lib/api_contract.py). SMTP delivery through the mail
agent (profile "mail") is a separate lane.
"""
from __future__ import annotations

import pytest

from lib.api_contract import dead_agent_endpoints

pytestmark = [
    pytest.mark.mail,
    pytest.mark.container,
]

DOMAIN = "mail.e2e-contract.test"
FAKE_OLLAMA_URL = "http://fake-ollama:11434"
FAKE_MODEL = "qwen3.5:9b"


@pytest.fixture(autouse=True, scope="module")
def mail_agent_unreachable(api_client):
    # domain create/patch/delete each schedule an Exim reload dispatch;
    # dead loopback keeps them fast and side-effect free.
    with dead_agent_endpoints(api_client, 1, ["mail"]):
        yield


@pytest.fixture()
def domain(api_client) -> dict:
    response = api_client.post(
        "/mail/domains/1",
        json={"domain": DOMAIN, "dkim_enabled": True, "llm_enabled": False},
    )
    assert response.status_code == 201, response.text
    created = response.json()
    yield created
    api_client.delete(f"/mail/domains/{created['id']}")


@pytest.fixture(scope="module")
def llm_config(api_client) -> dict:
    """Point the seeded LLM provider at the deterministic fake-ollama.

    Migration d4a8f2e1b3c0 seeds provider 1 ("Local Ollama", base_url
    http://ollama:11434 - unresolvable in the e2e stack), model
    qwen3.5:9b and an enabled email_classification use-case config
    bound to them. Repointing the provider's base_url at the fake is the
    minimal wiring: the seeded use-case config then routes
    classification through the deterministic stub. The rows are desired
    state in a throwaway database and are not restored.
    """
    providers = api_client.get("/admin/llm/providers")
    assert providers.status_code == 200, providers.text
    seeded = next(
        (
            p
            for p in providers.json()
            if p["provider_type"] == "ollama" and p["is_enabled"]
        ),
        None,
    )
    assert seeded, "expected the migration-seeded enabled ollama provider"

    patched = api_client.patch(
        f"/admin/llm/providers/{seeded['id']}",
        json={"base_url": FAKE_OLLAMA_URL},
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["base_url"] == FAKE_OLLAMA_URL
    return {"provider_id": seeded["id"]}


def test_domain_crud_roundtrip_is_persisted_via_get(api_client, domain) -> None:
    assert domain["domain"] == DOMAIN
    assert domain["enabled"] is True
    assert domain["llm_enabled"] is False

    listed = api_client.get("/mail/domains/1").json()
    mine = next(d for d in listed if d["id"] == domain["id"])
    assert mine["domain"] == DOMAIN

    patched = api_client.patch(
        f"/mail/domains/{domain['id']}", json={"spam_filter_enabled": False}
    )
    assert patched.status_code == 200, patched.text
    detail = api_client.get(f"/mail/domains/detail/{domain['id']}")
    assert detail.status_code == 200
    assert detail.json()["spam_filter_enabled"] is False


def test_duplicate_domain_is_rejected(api_client, domain) -> None:
    response = api_client.post("/mail/domains/1", json={"domain": DOMAIN})
    assert response.status_code == 400, response.text


def test_dkim_key_material_is_generated_and_listed(api_client, domain) -> None:
    # DKIM keys are generated inline on create (dkim_enabled=True); the
    # observable surface is the per-domain DNS records listing.
    records = api_client.get(f"/mail/domains/{domain['id']}/dns-records")
    assert records.status_code == 200, records.text
    specs = {r["key"]: r for r in records.json()["records"]}
    assert "dkim" in specs
    assert specs["dkim"]["type"] == "TXT"
    assert f"._domainkey.{DOMAIN}" in specs["dkim"]["name"]
    assert specs["dkim"]["value"].startswith("v=DKIM1; k=rsa; p=")
    # the default per-domain hardening toggles produce the published
    # SPF/DMARC records too
    assert specs["spf"]["value"].startswith("v=spf1 ")
    assert specs["dmarc"]["name"] == f"_dmarc.{DOMAIN}"


def test_mail_user_crud_roundtrip(api_client, domain) -> None:
    created = api_client.post(
        f"/mail/users/{domain['id']}",
        json={"username": "contractuser", "password": "e2e-pass-123456"},
    )
    assert created.status_code == 201, created.text
    user_id = created.json()["id"]
    assert created.json()["username"] == "contractuser"

    listed = api_client.get(f"/mail/users/{domain['id']}").json()
    assert any(u["id"] == user_id for u in listed)

    duplicate = api_client.post(
        f"/mail/users/{domain['id']}", json={"username": "contractuser"}
    )
    assert duplicate.status_code == 400, duplicate.text

    # full email addresses are rejected: only the local part is valid
    full_address = api_client.post(
        f"/mail/users/{domain['id']}", json={"username": f"other@{DOMAIN}"}
    )
    assert full_address.status_code == 422, full_address.text

    assert api_client.delete(f"/mail/users/{user_id}").status_code == 204


def test_provider_test_roundtrip_hits_fake_ollama(api_client, llm_config) -> None:
    # The provider test endpoint does a real chat request through the
    # provider registry (explicit selects, no lazy relationships) - the
    # one LLM route that works end to end today. The fake answers the
    # "Say 'ok'" prompt with its deterministic DEFAULT-category JSON
    # (no keyword matches), which is the live proof that the gateway
    # really talks to fake-ollama with the seeded model.
    response = api_client.post(f"/admin/llm/providers/{llm_config['provider_id']}/test")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "success"
    assert body["model"] == FAKE_MODEL
    assert '"category": "legitimate"' in body["response"]
    assert '"confidence": 0.5' in body["response"]


def test_domain_classify_endpoint_is_broken_by_lazy_relationship_loading(
    api_client, domain, llm_config
) -> None:
    # KNOWN DEFECT (pinned as today's behavior of record):
    # shared/llm_client.py:classify_for_use_case touches the lazy
    # relationships config.provider / config.model (llm_client.py:334) on
    # an AsyncSession-loaded row; SQLAlchemy raises MissingGreenlet and
    # POST /mail/domains/{id}/classify answers 500 instead of running
    # the classification. When the fix lands (eager-load the
    # relationships in get_use_case_config, e.g. selectinload), flip
    # this to the real deterministic expectations:
    #   POST .../classify {"subject": "Invoice for December", "sender":
    #   "billing@vendor.example", "body_preview": "Your invoice is
    #   attached; payment due in 10 days."} -> 200 with category
    #   "important", confidence 0.95, reason containing "invoice",
    #   default_action "deliver", provider "ollama", model "qwen3.5:9b"
    #   (fake-ollama keyword rule: "invoice" -> important).
    enable = api_client.patch(
        f"/mail/domains/{domain['id']}", json={"llm_enabled": True}
    )
    assert enable.status_code == 200, enable.text

    response = api_client.post(
        f"/mail/domains/{domain['id']}/classify",
        json={
            "subject": "Invoice for December",
            "sender": "billing@vendor.example",
            "body_preview": "Your invoice is attached; payment due in 10 days.",
        },
    )
    assert response.status_code == 500, response.text


def test_classify_inbound_is_broken_by_the_same_defect(
    api_client, domain, llm_config
) -> None:
    # Same lazy-loading defect as the domain-classify endpoint; the
    # inbound path additionally stores nothing - the message row is
    # only written after a successful classification. Fix-forward
    # expectations: 200 {"classified": true, "category": "important",
    # "confidence": 0.95, "action": "deliver"} (subject "Renewal
    # notice" -> fake-ollama keyword rule "renewal notice" -> important)
    # and GET /mail/messages/{domain_id} shows the stored message with
    # llm_category "important", llm_provider "ollama", status
    # "classified", action_taken "deliver".
    enable = api_client.patch(
        f"/mail/domains/{domain['id']}", json={"llm_enabled": True}
    )
    assert enable.status_code == 200, enable.text

    response = api_client.post(
        "/mail/classify-inbound",
        json={
            "domain_id": domain["id"],
            "message_id": "<e2e-inbound-1@vendor.example>",
            "sender": "billing@vendor.example",
            "recipients": [f"postmaster@{DOMAIN}"],
            "subject": "Renewal notice",
            "size_bytes": 2048,
            "body_preview": "Your renewal notice: the license expires soon.",
        },
    )
    assert response.status_code == 500, response.text
    stored = api_client.get(f"/mail/messages/{domain['id']}").json()
    assert all(
        m["message_id"] != "<e2e-inbound-1@vendor.example>" for m in stored
    )
