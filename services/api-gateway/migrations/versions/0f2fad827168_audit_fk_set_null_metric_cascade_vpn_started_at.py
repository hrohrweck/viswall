"""audit fk set null, metric snapshots cascade, vpn started_at

Revision ID: 0f2fad827168
Revises: e5a9c3d7f1b2
Create Date: 2026-12-16

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = '0f2fad827168'
down_revision: Union[str, None] = 'e5a9c3d7f1b2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# (constraint name, table, referenced table, column, ON DELETE action)
FK_SWAPS = [
    ('audit_logs_instance_id_fkey', 'audit_logs', 'instances', 'instance_id', 'SET NULL'),
    ('audit_logs_user_id_fkey', 'audit_logs', 'users', 'user_id', 'SET NULL'),
    ('metric_snapshots_instance_id_fkey', 'metric_snapshots', 'instances', 'instance_id', 'CASCADE'),
]


def upgrade() -> None:
    for name, table, ref_table, column, ondelete in FK_SWAPS:
        if name == 'metric_snapshots_instance_id_fkey':
            # Pre-existing chain drift: the initial migration created
            # metric_snapshots WITHOUT the instance FK (cd52fd4f0cd2's
            # docstring records it as out-of-scope drift), so a fresh chain
            # has nothing to drop while databases built from the ORM carry
            # the default-named FK. IF EXISTS covers both worlds.
            op.execute(f'ALTER TABLE {table} DROP CONSTRAINT IF EXISTS {name}')
        else:
            op.drop_constraint(name, table, type_='foreignkey')
        # NOT VALID keeps the ACCESS EXCLUSIVE lock short on the audited
        # tables; VALIDATE afterwards takes only SHARE UPDATE EXCLUSIVE.
        op.create_foreign_key(
            name, table, ref_table, [column], ['id'],
            ondelete=ondelete, postgresql_not_valid=True,
        )
        op.execute(f'ALTER TABLE {table} VALIDATE CONSTRAINT {name}')

    op.add_column('vpn_servers', sa.Column('started_at', sa.DateTime(), nullable=True))


def downgrade() -> None:
    op.drop_column('vpn_servers', 'started_at')

    for name, table, ref_table, column, _ondelete in FK_SWAPS:
        op.drop_constraint(name, table, type_='foreignkey')
        op.create_foreign_key(
            name, table, ref_table, [column], ['id'],
            postgresql_not_valid=True,
        )
        op.execute(f'ALTER TABLE {table} VALIDATE CONSTRAINT {name}')
