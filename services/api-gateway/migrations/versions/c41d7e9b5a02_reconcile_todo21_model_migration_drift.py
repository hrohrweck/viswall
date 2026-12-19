"""reconcile model/migration drift (todo 21): qos_policies.interface_id FK

Closes the last of the three drift deltas E2E-deploy-495 recorded (deferred
as "todo 21" in cd52fd4f0cd2's docstring). The other two deltas were closed
model-side — `llm_models.provider_id` now declares the `ondelete=CASCADE`
the chain already had, and `MailAlias.source` now declares the
`ix_mail_aliases_source` index the chain already creates.

This migration adds the FK the models always declared but no chain
migration ever created: `qos_policies.interface_id` →
`network_interfaces.id`. Orphan-safe: dangling `interface_id` values
(nullable column) are NULLed before the constraint is added, so a
production upgrade cannot fail on stale rows.

Revision ID: c41d7e9b5a02
Revises: 0f2fad827168
Create Date: 2026-12-19 09:00:00.000000

"""
from typing import Sequence, Union

from alembic import op


revision: str = "c41d7e9b5a02"
down_revision: Union[str, None] = "0f2fad827168"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        "UPDATE qos_policies "
        "SET interface_id = NULL "
        "WHERE interface_id IS NOT NULL "
        "  AND interface_id NOT IN (SELECT id FROM network_interfaces)"
    )
    op.create_foreign_key(
        "qos_policies_interface_id_fkey",
        "qos_policies",
        "network_interfaces",
        ["interface_id"],
        ["id"],
    )


def downgrade() -> None:
    op.drop_constraint(
        "qos_policies_interface_id_fkey", "qos_policies", type_="foreignkey"
    )
