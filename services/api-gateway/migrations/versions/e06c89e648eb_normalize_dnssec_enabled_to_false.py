"""normalize dnssec_enabled to false

DNSSEC signing is not implemented end-to-end: the agent renders synthetic
key material and the gateway now rejects every enable path with 400. Any
dns_zones/dns_servers rows with dnssec_enabled=true predate that gate;
this migration flips them to false and writes one audit_logs row per
changed row (action='update', old/new value {"dnssec_enabled": ...}) so
the normalization is traceable like any other change.

Downgrade restores exactly the rows this migration flipped, identified by
the audit_logs rows it wrote (action='update' on the matching
resource_type with old_value->>'dnssec_enabled' = 'true' and
new_value->>'dnssec_enabled' = 'false'), and removes those audit rows so
repeated upgrade/downgrade cycles stay idempotent.

Revision ID: e06c89e648eb
Revises: 7cdac0b2407f
Create Date: 2026-12-28 10:00:00.000000

"""

from typing import Sequence, Union

from alembic import op


# revision identifiers, used by Alembic.
revision: str = "e06c89e648eb"
down_revision: Union[str, None] = "579ba1d2bf1d"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TABLES = ("dns_zones", "dns_servers")


def _audit_rows(table: str) -> str:
    # The app's own update handlers never log this exact value shape
    # (resource_type + old/new dnssec_enabled pair), so the predicate
    # identifies only the rows written by this migration.
    return (
        "SELECT id, resource_id FROM audit_logs "
        "WHERE action = 'update' "
        f"AND resource_type = '{table}' "
        "AND old_value ->> 'dnssec_enabled' = 'true' "
        "AND new_value ->> 'dnssec_enabled' = 'false'"
    )


def upgrade() -> None:
    for table in _TABLES:
        op.execute(
            "INSERT INTO audit_logs "
            "(user_id, instance_id, action, resource_type, resource_id, "
            "old_value, new_value, ip_address, timestamp) "
            "SELECT NULL, NULL, 'update', "
            f"'{table}', id::text, "
            "'{\"dnssec_enabled\": true}', "
            "'{\"dnssec_enabled\": false}', "
            "NULL, now() "
            f"FROM {table} WHERE dnssec_enabled = true"
        )
        op.execute(
            f"UPDATE {table} SET dnssec_enabled = false WHERE dnssec_enabled = true"
        )


def downgrade() -> None:
    for table in _TABLES:
        op.execute(
            f"UPDATE {table} SET dnssec_enabled = true "
            f"WHERE id IN (SELECT resource_id::int FROM ({_audit_rows(table)}) "
            "AS flipped)"
        )
        op.execute(
            f"DELETE FROM audit_logs WHERE id IN "
            f"(SELECT id FROM ({_audit_rows(table)}) AS flipped)"
        )
