"""Schema-boundary validator tests (plan todo 8).

Pure Pydantic tests: blank NAT targets normalize to None, the mailbox
username must be a local part, and the NAT injection guard still raises.
No database, no HTTP, no fixtures.
"""

import pytest
from pydantic import ValidationError

from shared.schemas import MailUserCreate, NATRuleCreate


LOCAL_PART_MSG = (
    "Mailbox username must be the local part only: letters, digits, '.', '_', '+', '-'; "
    "it must start and end with a letter or digit"
)


class TestNatBlankTargets:
    def test_snat_with_blank_to_destination_normalizes_to_none(self):
        rule = NATRuleCreate(
            name="n", type="snat", to_source="203.0.113.10", to_destination=""
        )
        assert rule.to_source == "203.0.113.10"
        assert rule.to_destination is None

    def test_all_blank_pair_normalizes_both_to_none(self):
        rule = NATRuleCreate(name="n", type="snat", to_source="", to_destination="")
        assert rule.to_source is None
        assert rule.to_destination is None

    def test_dnat_with_port_target_and_blank_to_source_validates(self):
        rule = NATRuleCreate(
            name="n", type="dnat", to_destination="192.0.2.1:80", to_source=""
        )
        assert rule.to_destination == "192.0.2.1:80"
        assert rule.to_source is None

    def test_injection_guard_survives_blank_tolerance(self):
        with pytest.raises(ValidationError):
            NATRuleCreate(name="n", type="dnat", to_source="1.2.3.4\nflush chain input")

    def test_whitespace_only_target_normalizes_to_none(self):
        rule = NATRuleCreate(name="n", type="snat", to_source="   ", to_destination=None)
        assert rule.to_source is None


class TestMailboxLocalPart:
    def test_plain_local_part_validates(self):
        user = MailUserCreate(username="alice", password="x" * 12)
        assert user.username == "alice"

    @pytest.mark.parametrize("username", ["alice@test.example", "al ice", "-alice"])
    def test_non_local_part_usernames_raise_with_message(self, username):
        with pytest.raises(ValidationError) as exc_info:
            MailUserCreate(username=username, password="x" * 12)
        assert LOCAL_PART_MSG in str(exc_info.value)

    def test_minimal_create_with_only_username_validates(self):
        user = MailUserCreate(username="postmaster")
        assert user.username == "postmaster"
