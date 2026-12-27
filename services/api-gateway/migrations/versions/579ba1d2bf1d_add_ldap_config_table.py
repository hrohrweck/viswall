"""add_ldap_config_table

Persists the LDAP/AD connection settings that previously lived in a
module-level dict in routers/auth.py (lost on restart, invisible across
gunicorn workers). Single-row table keyed 'default'; bind_password is
stored in plaintext like LLMProvider.api_key.

Revision ID: 579ba1d2bf1d
Revises: 7cdac0b2407f
Create Date: 2026-12-27 10:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = '579ba1d2bf1d'
down_revision: Union[str, None] = '7cdac0b2407f'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Create-table only: the singleton row is written by POST /auth/ldap-config.
    op.create_table(
        'ldap_config',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('key', sa.String(length=20), nullable=False),
        sa.Column('server_url', sa.String(length=500), nullable=False),
        sa.Column('bind_dn', sa.String(length=255), nullable=False),
        sa.Column('bind_password', sa.String(length=500), nullable=False),
        sa.Column('base_dn', sa.String(length=255), nullable=False),
        sa.Column('user_filter', sa.String(length=255), nullable=False),
        sa.Column('group_filter', sa.String(length=255), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=True),
        sa.Column('updated_at', sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('key')
    )


def downgrade() -> None:
    op.drop_table('ldap_config')
