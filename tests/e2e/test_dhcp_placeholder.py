"""Scaffolding placeholder for the dhcp E2E capability (SCOPE GAP).

dhcp-service is commented out of the compose stack and has no runtime;
this placeholder only keeps collection and manifest validation consistent.
Replaced only when the service is wired back in (T8/T9/T12/T13).
"""
import pytest

# placeholder: replaced by T8/T9/T12/T13
@pytest.mark.dhcp
@pytest.mark.vm
def test_dhcp_capability_placeholder() -> None:
    """No-op: proves manifest wiring and collection work today."""
    assert True
