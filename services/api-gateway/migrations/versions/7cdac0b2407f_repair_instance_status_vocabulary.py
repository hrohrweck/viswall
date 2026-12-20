"""repair instance status vocabulary

Repairs rows poisoned by the heartbeat writer that stored agent-supplied
status verbatim: firewall/vpn agents POST {"status": "ok"}, which is not
part of the InstanceResponse vocabulary (active|inactive|error|maintenance)
and makes GET /instances 500 on validation.

Revision ID: 7cdac0b2407f
Revises: c41d7e9b5a02
Create Date: 2026-12-20 09:00:58.162976

"""
from typing import Sequence, Union

from alembic import op


# revision identifiers, used by Alembic.
revision: str = "7cdac0b2407f"
down_revision: Union[str, None] = "c41d7e9b5a02"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Same explicit mapping the gateway applies at the heartbeat writer
    # (routers/instances.py): 'ok'->active, enum passthrough, unknown->error.
    op.execute(
        "UPDATE instances SET status = CASE "
        "WHEN status IS NULL OR status = '' THEN 'active' "
        "WHEN status = 'ok' THEN 'active' "
        "WHEN status IN ('active','inactive','error','maintenance') THEN status "
        "ELSE 'error' END"
    )


def downgrade() -> None:
    # Data repair is not reversible ('error' rows cannot be mapped back
    # to their original words); downgrade is a deliberate no-op so the
    # e2e upgrade/downgrade lane stays green.
    pass
