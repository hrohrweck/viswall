"""Payload validator tests: BIND config injection is rejected at parse time."""

from __future__ import annotations

import base64

import pytest
from fastapi.testclient import TestClient

from viswall_dns_agent.payloads import (
    DNSRecordPayload,
    DNSZonePayload,
    DNSServerConfigPayload,
    TSIGKeyPayload,
)

VALID_SECRET = base64.b64encode(b"0" * 32).decode("ascii")


def _record(**overrides) -> DNSRecordPayload:
    base = dict(name="www", record_type="A", content="192.0.2.1")
    return DNSRecordPayload(**{**base, **overrides})


def _zone(**overrides) -> DNSZonePayload:
    base = dict(
        id=1,
        name="example.com",
        zone_type="master",
        serial=2026090512,
        refresh=3600,
        retry=600,
        expire=86400,
        minimum_ttl=3600,
    )
    return DNSZonePayload(**{**base, **overrides})


def _server(**overrides) -> DNSServerConfigPayload:
    base = dict(
        server_id=7,
        name="node0-dns",
        is_recursive=False,
    )
    return DNSServerConfigPayload(**{**base, **overrides})


class TestTSIGSecret:
    def test_valid_base64_accepted(self) -> None:
        assert TSIGKeyPayload(id=1, name="k", secret=VALID_SECRET).secret == VALID_SECRET

    @pytest.mark.parametrize(
        "secret",
        [
            "not base64!",
            "placeholder-secret-01",  # hyphens are outside the base64 alphabet
            "",
        ],
    )
    def test_invalid_base64_rejected(self, secret: str) -> None:
        with pytest.raises(Exception):
            TSIGKeyPayload(id=1, name="k", secret=secret)


class TestTSIGNameAndAlgorithm:
    @pytest.mark.parametrize("name", ["k", "axfr-key", "tsig.example.com"])
    def test_valid_names_accepted(self, name: str) -> None:
        assert TSIGKeyPayload(id=1, name=name, secret=VALID_SECRET).name == name

    @pytest.mark.parametrize(
        "name",
        [
            'x"; zone "evil" { type master; file "/tmp/evil"; }; key "y',
            'key "y"; };',
            "has space",
            "line1\nline2",
            "",
        ],
    )
    def test_injection_names_rejected(self, name: str) -> None:
        with pytest.raises(Exception):
            TSIGKeyPayload(id=1, name=name, secret=VALID_SECRET)

    @pytest.mark.parametrize("algorithm", ["hmac-sha256", "hmac-sha512"])
    def test_supported_algorithms_accepted(self, algorithm: str) -> None:
        payload = TSIGKeyPayload(
            id=1, name="k", algorithm=algorithm, secret=VALID_SECRET
        )
        assert payload.algorithm == algorithm

    @pytest.mark.parametrize(
        "algorithm",
        ["hmac-md5", "HMAC-SHA256", 'hmac-sha256"; };', ""],
    )
    def test_unsupported_algorithms_rejected(self, algorithm: str) -> None:
        with pytest.raises(Exception):
            TSIGKeyPayload(id=1, name="k", algorithm=algorithm, secret=VALID_SECRET)


class TestRecordValidation:
    @pytest.mark.parametrize(
        "name",
        [
            "@",
            "www",
            "_sip._tcp",
            "mail._domainkey",
            "_dmarc",
            "mx1.example.com.",
            "trailing-dot.",  # absolute name — optional trailing dot is valid
        ],
    )
    def test_valid_record_names_accepted(self, name: str) -> None:
        assert _record(name=name).name == name

    @pytest.mark.parametrize(
        "name",
        [
            'x"; }; include "/etc/bind/rndc.key"; #',
            "../../etc",
            "-leading-hyphen",
            "trailing-hyphen-",
            ".leading-dot",
            "",
            "a" * 255,
        ],
    )
    def test_invalid_record_names_rejected(self, name: str) -> None:
        with pytest.raises(Exception):
            _record(name=name)

    def test_unsupported_record_type_rejected(self) -> None:
        with pytest.raises(Exception):
            _record(record_type="CONFIG")

    @pytest.mark.parametrize("record_type", ["A", "AAAA", "TXT", "MX", "SOA", "SRV"])
    def test_supported_record_types_accepted(self, record_type: str) -> None:
        assert _record(record_type=record_type).record_type == record_type

    @pytest.mark.parametrize(
        "content",
        [
            'x"; }; include "/etc/bind/rndc.key"; #',
            "line1\nline2",
            "line1\r\nline2",
            "v=DKIM1; k=rsa; p=abc",  # semicolon breaks zone files
            "a(b)c",
        ],
    )
    def test_injection_content_rejected_for_non_txt(self, content: str) -> None:
        with pytest.raises(Exception):
            _record(record_type="A", content=content)

    def test_empty_content_rejected_for_non_txt(self) -> None:
        with pytest.raises(Exception):
            _record(record_type="A", content="")

    def test_txt_content_stays_free_text(self) -> None:
        record = _record(
            record_type="TXT", content='x"; include "/etc/bind/rndc.key"; #\n'
        )
        assert record.content.startswith('x"')

    def test_txt_empty_content_allowed(self) -> None:
        assert _record(record_type="TXT", content="").content == ""

    def test_caa_quoted_content_accepted(self) -> None:
        record = _record(record_type="CAA", content='0 issue "letsencrypt.org"')
        assert record.content == '0 issue "letsencrypt.org"'

    @pytest.mark.parametrize(
        "content",
        [
            '0 issue "letsencrypt.org"; };',
            '0 issue\n"letsencrypt.org"',
            "0 iwildcert (wildcard)",
        ],
    )
    def test_caa_injection_content_still_rejected(self, content: str) -> None:
        with pytest.raises(Exception):
            _record(record_type="CAA", content=content)


class TestZoneValidation:
    @pytest.mark.parametrize(
        "name", ["example.com", "example.internal", "1.0.10.in-addr.arpa", "localhost"]
    )
    def test_valid_zone_names_accepted(self, name: str) -> None:
        assert _zone(name=name).name == name

    @pytest.mark.parametrize(
        "name",
        [
            "../../etc",
            'x"; }; include "/etc/bind/rndc.key"; #',
            ".leading.dot",
            "trailing.dot.",
            "-hyphen",
            "hyphen-",
            "",
            "a" * 254,
        ],
    )
    def test_invalid_zone_names_rejected(self, name: str) -> None:
        with pytest.raises(Exception):
            _zone(name=name)

    def test_unsupported_zone_type_rejected(self) -> None:
        with pytest.raises(Exception):
            _zone(zone_type="evil")

    @pytest.mark.parametrize("zone_type", ["master", "slave", "forward", "stub"])
    def test_supported_zone_types_accepted(self, zone_type: str) -> None:
        assert _zone(zone_type=zone_type).zone_type == zone_type

    @pytest.mark.parametrize(
        "address",
        [
            "192.0.2.10",
            "192.0.2.10:53",
            "2001:db8::1",
            "[2001:db8::1]:5353",
            "ns1.example.com",
            "ns1.example.com:53",
        ],
    )
    def test_valid_master_addresses_accepted(self, address: str) -> None:
        assert _zone(master_server_address=address).master_server_address == address

    @pytest.mark.parametrize(
        "address",
        [
            "192.0.2.10:99999",
            "192.0.2.10:abc",
            "[2001:db8::1",
            'ns1"; }; include "/etc/passwd"; #',
            "192.0.2.10:",
        ],
    )
    def test_invalid_master_addresses_rejected(self, address: str) -> None:
        with pytest.raises(Exception):
            _zone(master_server_address=address)


class TestServerListValidation:
    @pytest.mark.parametrize(
        "field, entries",
        [
            ("forwarders", ["185.12.64.1", "2001:db8::53"]),
            ("allow_query", ["0.0.0.0/0", "::/0", "10.0.0.0/8"]),
            ("allow_transfer", ["127.0.0.1", "::1", "93.111.66.28"]),
            ("also_notify", ["93.111.66.28"]),
        ],
    )
    def test_valid_ip_lists_accepted(self, field: str, entries: list[str]) -> None:
        assert getattr(_server(**{field: entries}), field) == entries

    @pytest.mark.parametrize(
        "field, entries",
        [
            ("forwarders", ["185.12.64.1:53"]),
            ("allow_query", ["not-an-ip"]),
            ("allow_transfer", ['x"; }; include "/etc/passwd"; #']),
            ("also_notify", ["../../etc"]),
            ("forwarders", ["10.0.0.0/33"]),
        ],
    )
    def test_invalid_ip_lists_rejected(self, field: str, entries: list[str]) -> None:
        with pytest.raises(Exception):
            _server(**{field: entries})

    def test_valid_listening_addresses_accepted(self) -> None:
        addresses = ["46.4.63.216", "2a01:4f8:140:22ef::2", "fe80::1%eth0"]
        assert _server(listening_addresses=addresses).listening_addresses == addresses

    def test_invalid_listening_address_rejected(self) -> None:
        with pytest.raises(Exception):
            _server(listening_addresses=["*; }"])

    def test_defaults_pass_validation(self) -> None:
        payload = DNSServerConfigPayload(server_id=1, name="node0-dns")
        assert payload.listening_addresses == ["0.0.0.0", "::"]
        assert payload.allow_query == ["0.0.0.0/0", "::/0"]


class TestApplyEndpointRejectsInjection:
    """End-to-end: FastAPI returns 422 for poisoned /dns/apply payloads."""

    @pytest.fixture
    def client(self, tmp_path, monkeypatch) -> TestClient:
        import uuid

        from viswall_dns_agent import api as api_module
        from viswall_dns_agent.agent import DNSAgent
        from viswall_dns_agent.config import AgentConfig

        key = "vw-test-" + uuid.uuid4().hex
        cfg = AgentConfig(
            named_conf_path=str(tmp_path / "named.conf.local"),
            named_options_path=str(tmp_path / "named.conf.options"),
            zones_dir=str(tmp_path / "zones"),
            keys_dir=str(tmp_path / "keys"),
            allow_commands=False,
            instance_api_key=key,
            gateway_url=None,
            instance_id=None,
            heartbeat_interval=30,
            api_host="127.0.0.1",
            api_port=8082,
        )
        monkeypatch.setattr(api_module, "config", cfg)
        monkeypatch.setattr(api_module, "agent", DNSAgent(cfg))
        self._key = key
        return TestClient(api_module.app)

    def _payload(self, **overrides) -> dict:
        base = _server().model_dump()
        base["zones"] = [
            {**_zone().model_dump(), "records": [_record().model_dump()]}
        ]
        return {**base, **overrides}

    def _post(self, client: TestClient, payload: dict) -> int:
        return client.post(
            "/dns/apply", json=payload, headers={"X-Instance-Key": self._key}
        ).status_code

    def test_injection_zone_name_gets_422(self, client) -> None:
        payload = self._payload()
        payload["zones"][0]["name"] = 'x"; }; include "/etc/bind/rndc.key"; #'
        assert self._post(client, payload) == 422

    def test_injection_record_content_gets_422(self, client) -> None:
        payload = self._payload()
        payload["zones"][0]["records"][0]["content"] = "a\ninclude \"/etc/passwd\""
        assert self._post(client, payload) == 422

    def test_newline_secret_gets_422(self, client) -> None:
        payload = self._payload()
        payload["tsig_keys"] = [
            {"id": 1, "name": "k", "secret": "line1\nline2"}
        ]
        assert self._post(client, payload) == 422

    def test_poisoned_tsig_key_name_gets_422(self, client) -> None:
        payload = self._payload()
        payload["tsig_keys"] = [
            {
                "id": 1,
                "name": 'x"; zone "evil" { type master; file "/tmp/evil"; }; key "y',
                "secret": VALID_SECRET,
            }
        ]
        assert self._post(client, payload) == 422

    def test_poisoned_tsig_algorithm_gets_422(self, client) -> None:
        payload = self._payload()
        payload["tsig_keys"] = [
            {
                "id": 1,
                "name": "k",
                "algorithm": 'hmac-sha256"; };',
                "secret": VALID_SECRET,
            }
        ]
        assert self._post(client, payload) == 422

    def test_path_traversal_zone_name_gets_422(self, client) -> None:
        payload = self._payload()
        payload["zones"][0]["name"] = "../../etc"
        assert self._post(client, payload) == 422
